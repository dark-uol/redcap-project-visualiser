#!/bin/bash
# Makes every committed vector file again with REDCap itself (Docker needed; takes a while). See README.md.
#   python/tests/redcap_vectors.json, redcap_action_tag_vectors.json                  the project with events (arms, a repeating event)
#   python/tests/redcap_classic_vectors.json, redcap_classic_action_tag_vectors.json   the same project as a classic one (no events)
#   python/tests/redcap_norepeat_vectors.json                                          the same kind of project with two events and nothing repeating, and one whose repeating form is used in two events (both very small)
#   python/tests/redcap_browser_vectors.json, redcap_classic_browser_vectors.json, redcap_norepeat_browser_vectors.json, redcap_crossevent_browser_vectors.json   what REDCap's page JavaScript does with the logic
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$PWD"
PYTHON="uv run --no-project --python 3.14 python"
COMPOSE="docker-compose -f php-oracle/docker-compose.yml"
VARIANTS=("" classic norepeat crossevent)                         # php-oracle/variants.py: the first project, then the others by name
stem() { echo "synth${1:+_$1}"; }                               # out/<stem>_spec.json ...; fixtures/synthetic[_name].xml; python/tests/redcap_[name_]*vectors.json
probe() { fresh; ./php-oracle/run.sh "$@" 2>&1 | quiet; }       # fresh database, then one REDCap script
quiet() { grep -v "^ Container\|^ Network\|Volume" || true; }   # compose's progress lines
fresh() { $COMPOSE down -v 2>&1 | quiet; }                      # a fresh database: the project is imported every run

# remove the previous run's outputs first, so nothing stale survives a failed step. Only the files this script writes into
# php-oracle/out/ are removed; that folder also holds other scripts' outputs (real-project comparisons, logs), which are left alone.
GENERATED_OUTPUTS=()
for variant in "${VARIANTS[@]}"; do
  name=$(stem "$variant")
  GENERATED_OUTPUTS+=("${name}_spec" "${name}_oracle" "${name}_js" "${name}_js_oracle" "redcap_${variant:+${variant}_}browser_vectors")
  if [ "$variant" = "" ] || [ "$variant" = classic ]; then GENERATED_OUTPUTS+=("${name}_oracle_keep"); fi   # form display logic runs with "keep" in these two only
done
mkdir -p php-oracle/out   # gitignored, so a fresh checkout does not have it; the steps below write into it
for name in "${GENERATED_OUTPUTS[@]}"; do rm -f -- "php-oracle/out/$name.json"; done

# the projects (fixtures/*.xml) and the probes (out/*_spec.json)
for variant in "${VARIANTS[@]}"; do $PYTHON php-oracle/synth_project.py build $variant; done

# the server: REDCap evaluates every probe for every record, event and instance; the "keep" run is form display logic with "keep forms that have data" on
for variant in "${VARIANTS[@]}"; do
  name=$(stem "$variant"); fixture="/work/fixtures/synthetic${variant:+_$variant}.xml"
  if [ "$variant" = "" ] || [ "$variant" = classic ]; then probe probe.php "$fixture" "/out/${name}_spec.json" "/out/${name}_oracle_keep.json" keep; fi
  probe probe.php "$fixture" "/out/${name}_spec.json" "/out/${name}_oracle.json"
done

# the browser: REDCap builds each page, then its own JavaScript runs in Node
for variant in "${VARIANTS[@]}"; do
  name=$(stem "$variant")
  probe jsprobe.php "/work/fixtures/synthetic${variant:+_$variant}.xml" "/out/${name}_spec.json" "/out/${name}_js.json"
done
fresh

cd php-oracle
for variant in "${VARIANTS[@]}"; do
  name=$(stem "$variant")
  TZ=UTC node js_oracle.mjs "out/${name}_js.json" "out/${name}_spec.json" "out/${name}_js_oracle.json"
done

# join the answers with the specs: the vector files (the action-tag ones are split off by merge)
for variant in "${VARIANTS[@]}"; do $PYTHON synth_project.py merge $variant; done
for variant in "${VARIANTS[@]}"; do $PYTHON compare_js.py ${variant:+--$variant} --write | tail -1; done
# only now do the browser vectors reach python/tests/ (compare_js.py --write alone writes into out/)
for variant in "${VARIANTS[@]}"; do cp "out/redcap_${variant:+${variant}_}browser_vectors.json" ../python/tests/; done
cd ..
echo "vector files written to python/tests/"

# replay the new vectors through the Python suite, so a bad regeneration fails here (set -e stops the script on a failure)
(cd "$REPO/python" && uv run --no-project --python 3.14 python -m unittest discover -s tests -t .)
