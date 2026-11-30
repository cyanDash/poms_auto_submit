# confirm "question": y/N on stdin; anything but y/yes (incl. EOF, no tty) is no.
confirm() { local a=""; printf '%s [y/N] ' "$1" >&2; read -r a || true; [[ $a == [yY] || $a == [yY][eE][sS] ]]; }
