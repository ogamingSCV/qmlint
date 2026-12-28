"""python3 tests/launch.py <qmlint | -> [args]: run qmlint from cached bytecode.

Python compiles a script on every start, for qmlint longer than most test runs need for the
rest. '-' reads the script from stdin, like 'python3 -' at the other end of ssh_collect.
test_cli.py and the update tests start qmlint directly."""

import hashlib
import marshal
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "__pycache__")


def load(path):
    """The code object of a script; only ever caches the qmlint of this repository."""
    if path == "-":
        source = sys.stdin.buffer.read()
    else:
        with open(path, "rb") as f:
            source = f.read()
    name = "<stdin>" if path == "-" else path
    prefix = "launch-%s-%s-" % (sys.implementation.cache_tag, "stdin" if path == "-" else "file")
    cached = os.path.join(CACHE, prefix + hashlib.sha256(source + name.encode()).hexdigest())
    try:
        with open(cached, "rb") as f:
            return marshal.loads(f.read())
    except (OSError, EOFError, ValueError, TypeError):
        pass
    code = compile(source, name, "exec")
    with open(os.path.join(os.path.dirname(HERE), "qmlint"), "rb") as f:
        if f.read() != source:
            return code
    try:
        os.makedirs(CACHE, exist_ok=True)
        for old in os.listdir(CACHE):
            if old.startswith(prefix) and not old.endswith(".tmp"):
                os.unlink(os.path.join(CACHE, old))
        tmp = "%s.%d.tmp" % (cached, os.getpid())
        with open(tmp, "wb") as f:
            f.write(marshal.dumps(code))
        os.replace(tmp, cached)                # other workers never see half a file
    except OSError:
        pass
    return code


if __name__ == "__main__":
    script = sys.argv[1]
    program = load(script)
    sys.argv = sys.argv[1:]
    sys.path[0] = "" if script == "-" else os.path.dirname(os.path.abspath(script))
    space = sys.modules["__main__"].__dict__
    for key in [k for k in space if not k.startswith("__")]:
        if key not in ("space", "program", "script"):
            del space[key]
    if script == "-":
        del space["__file__"]
    else:
        space["__file__"] = script
    exec(program, space)
