#!/usr/bin/env python
"""Migrates the files of one definition from the source SAM database to SBN SAM.

Derived from migrate_sam_files_drop_parents.py (H. Greenlee, 2021): same metadata
cleanup, same checks, same log lines and the same sbn.migrate flag (0 = migrated).
What differs:
  - It reads SBND and SBN metadata and locations for 100 files in one call
    (getMultipleMetadata with locations), not 4 calls per file. The writes
    (declareFile, addFileLocation) stay one call per file: SAM has no batch form.
  - --process K/N takes only the files whose name hashes to K of N, so N copies
    of this script can run at once on one definition. A rerun picks up what is
    not flagged yet, so a stopped run resumes.
  - sbn.migrate is set for a whole chunk in one call, only for files whose
    declaration and locations succeeded.
  - A failing file is logged ("Unable to migrate file ...") and skipped; the
    exit code is 1 if any file failed.
  - --dry-run reads everything and writes nothing. --include-scratch also copies
    scratch locations (tests only; the mirror skips them).

Usage: migrate_sam_files_parallel.py --def <definition> [--process K/N] [--chunk 100]
           [--dry-run] [--include-scratch] [-e experiment] [--limit n]
"""
from __future__ import print_function

import argparse
import sys
import time
import zlib

# Keys never migrated to the target database.
DROP_KEYS = ('file_id', 'process_id', 'create_date', 'update_date', 'update_user',
             'sbn.migrate', 'sbnd.genie_tune', 'sbnd.genie_tag')
RETRIES = 3


def in_process(name, index, count):
    """True if the file belongs to process `index` of `count`."""
    return (zlib.crc32(name.encode()) & 0xffffffff) % count == index


def parse_process(text):
    index, count = (int(part) for part in text.split('/'))
    if count < 1 or not 0 <= index < count:
        raise ValueError('--process must be K/N with 0 <= K < N, got %s' % text)
    return index, count


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def retry(call):
    """Run call(); retry on an exception with a growing pause, raise after RETRIES."""
    for attempt in range(1, RETRIES + 1):
        try:
            return call()
        except Exception:  # noqa: BLE001 -- the samweb client raises many types
            if attempt == RETRIES:
                raise
            time.sleep(2 * attempt)


def fix_md5(name, md):
    """Pads md5 checksums to 32 digits, as the original does."""
    if 'checksum' not in md:
        return
    fixed, changed = [], False
    for checksum in md['checksum']:
        if checksum.startswith('md5:'):
            value = checksum[4:]
            while len(value) < 32:
                value = '0' + value
                changed = True
            checksum = 'md5:%s' % value
        fixed.append(checksum)
    if changed:
        print('Fixing md5 checksum for file %s' % name)
        md['checksum'] = fixed


def target_metadata(md1, experiment):
    """The metadata to declare in the target database (no parents, as the original)."""
    md = dict(md1)
    md.pop('locations', None)
    md.pop('parents', None)
    for key in DROP_KEYS:
        md.pop(key, None)
    md['sbn.experiment'] = experiment
    md['loc.scratch'] = 0
    return md


class Migrator(object):
    def __init__(self, source, target, experiment, dry_run=False, include_scratch=False):
        self.source, self.target, self.experiment = source, target, experiment
        self.dry_run, self.include_scratch = dry_run, include_scratch
        self.declared = self.modified = self.locations = self.migrated = self.failed = 0
        self.queried = 0
        self.tag = 'DRY-RUN: ' if dry_run else ''

    def _write(self, call):
        if not self.dry_run:
            retry(call)

    def migrate_file(self, name, md1, md2):
        """Declares/updates one file and copies its locations. True if it can be flagged."""
        print('Checking metadata for file %s' % name)
        locs1 = md1.get('locations', [])
        md = target_metadata(md1, self.experiment)
        fix_md5(name, md)

        if md2 is None:
            print('%sDeclaring file %s in target database.' % (self.tag, name))
            self._write(lambda: self.target.declareFile(md=md))
            self.declared += 1
            locs2 = []
        else:
            update = {k: v for k, v in md.items()
                      if k not in md2 or (md2[k] != v and k != 'user')}
            if update:
                print('%sUpdating metadata for file %s in target database.' % (self.tag, name))
                self._write(lambda: self.target.modifyFileMetadata(name, md=update))
                self.modified += 1
            else:
                print('Metadata for file %s in target database is already up to date.' % name)
            locs2 = md2.get('locations', [])

        print('Checking locations for file %s' % name)
        have = set(loc['full_path'] for loc in locs2)
        if not locs1:
            print('No locations found.')
        for loc in locs1:
            path = loc['full_path']
            if path.find('/scratch/') > 0 and not self.include_scratch:
                print('Skipping scratch location %s' % path)
            elif path in have:
                print('Checking location %s' % path)
                print('Location already exists in target database.')
            else:
                print('Checking location %s' % path)
                print('%sAdding location in target database.' % self.tag)
                self._write(lambda loc=loc: self.target.addFileLocation(name, loc['location']))
                self.locations += 1
        return True

    def migrate_chunk(self, names):
        """Migrates a chunk of file names; flags the successful ones in one call."""
        self.queried += len(names)
        source = {md['file_name']: md for md in retry(
            lambda: self.source.getMultipleMetadata(names, locations=True))}
        target = {md['file_name']: md for md in retry(
            lambda: self.target.getMultipleMetadata(names, locations=True))}
        flagged = []
        for name in names:
            if name not in source:
                print('Unable to migrate file %s: not found in source database' % name)
                self.failed += 1
                continue
            try:
                self.migrate_file(name, source[name], target.get(name))
            except Exception as error:  # noqa: BLE001
                print('Unable to migrate file %s: %s: %s' % (name, type(error).__name__, error))
                self.failed += 1
                continue
            print('%sSetting parameter sbn.migrate to 0 in source database' % self.tag)
            flagged.append({'file_name': name, 'sbn.migrate': 0})
        if flagged:
            for md in flagged:
                print('%sUpdating metadata for file %s' % (self.tag, md['file_name']))
            self._write(lambda: self.source.modifyMetadata(flagged))
            self.migrated += len(flagged)

    def summary(self):
        print('\n%d files queried.' % self.queried)
        print('%d files declared.' % self.declared)
        print('%d files modified.' % self.modified)
        print('%d locations added.' % self.locations)
        print('%d files migrated.' % self.migrated)
        print('%d files failed.' % self.failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--def', dest='definition', required=True)
    parser.add_argument('-e', '--experiment', default='sbnd')
    parser.add_argument('--process', default='0/1')
    parser.add_argument('--chunk', type=int, default=100)
    parser.add_argument('--limit', type=int, default=0, help='first n files of the process (tests)')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--include-scratch', action='store_true')
    args = parser.parse_args(argv)
    index, count = parse_process(args.process)

    import samweb_client  # imported here so the tests can load this file without SAM
    source = samweb_client.SAMWebClient(experiment=args.experiment)
    target = samweb_client.SAMWebClient(experiment='sbn')

    dim = 'defname: %s minus sbn.migrate 0,2 with availability anylocation,anystatus' % args.definition
    names = sorted(n for n in source.listFiles(dimensions=dim) if in_process(n, index, count))
    if args.limit:
        names = names[:args.limit]
    print('Process %d/%d: %d files%s' % (index, count, len(names), ' (dry run)' if args.dry_run else ''))

    migrator = Migrator(source, target, args.experiment, args.dry_run, args.include_scratch)
    for chunk in chunks(names, args.chunk):
        migrator.migrate_chunk(chunk)
    migrator.summary()
    return 1 if migrator.failed else 0


if __name__ == '__main__':
    sys.exit(main())
