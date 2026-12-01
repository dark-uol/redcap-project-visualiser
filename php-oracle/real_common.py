"""What the real-project scripts (real_browser_compare.py, real_tags_compare.py) share: the redcap_display import path and the loading of out/.
Everything read here stays in out/ (gitignored); a real project's names and logic must never be copied elsewhere."""
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, '..', 'python'))
out = os.path.join(here, 'out')


def load_out(name):
    return json.load(open(os.path.join(out, name)))


def load_real_project():
    """out/project.json with no missing data labels (the real runs have none), as both comparisons build their model."""
    project = load_out('project.json')
    project['missingDataLabels'] = {}
    return project


def normalized(value):
    """PHP's json_encode writes an empty array for an empty map."""
    return {} if value == [] else value
