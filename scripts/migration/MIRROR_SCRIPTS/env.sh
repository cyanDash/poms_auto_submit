# Environment of a migration job (sourced by run_migration.sh): the python3 of the
# machine and the samweb client pinned on cvmfs. No sbndcode, no container (docs/adr/0038).
SAM_WEB_CLIENT_DIR="${SAM_WEB_CLIENT_DIR:-/cvmfs/fermilab.opensciencegrid.org/products/common/prd/sam_web_client/v3_6/NULL}"
export PATH="${SAM_WEB_CLIENT_DIR}/bin:${PATH}"
export PYTHONPATH="${SAM_WEB_CLIENT_DIR}/python${PYTHONPATH:+:${PYTHONPATH}}"
export BEARER_TOKEN_FILE="/tmp/bt_u$(id -u)_production"
export SAM_EXPERIMENT=sbnd
