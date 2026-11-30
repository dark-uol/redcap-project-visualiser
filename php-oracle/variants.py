"""The synthetic projects the oracle runs on, and the names of the files each one reads and writes (shared by synth_project.py, compare_js.py
and, as the list of names, regenerate.sh). The empty name is the first project (with events and repeating forms)."""
NAMES = ['classic', 'norepeat', 'crossevent']   # the variants other than the first, as the command-line words (regenerate.sh loops over these)


def _files(name):
    """One naming rule, which regenerate.sh follows too: fixtures/synthetic[_name].xml, out/synth[_name]_{spec,oracle,js,js_oracle}.json,
    python/tests/redcap_[name_]vectors.json and redcap_[name_]browser_vectors.json."""
    return {'stem': 'synth' + ('_' + name if name else ''), 'fixture': 'synthetic' + ('_' + name if name else ''),
            'server': 'redcap_%svectors.json' % (name + '_' if name else ''), 'browser': 'redcap_%sbrowser_vectors.json' % (name + '_' if name else '')}


VARIANTS = {name: _files(name) for name in [''] + NAMES}


def variant_in(arguments, prefix=''):
    """The variant a command line names: the word itself (``prefix`` ''), or ``--word`` (``prefix`` '--'); the first project when none."""
    for name in NAMES:
        if prefix + name in arguments:
            return name
    return ''
