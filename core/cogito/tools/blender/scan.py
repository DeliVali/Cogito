"""A script the `blender` tool will not run: one that deletes files or starts programs.

The tool runs the model's Python inside Blender, where the guard's shell rules do not
reach. On Linux, where bubblewrap starts and Blender is not a Flatpak, the process is
confined (`program.confined`). Elsewhere, and in a window the person has open (live mode),
this refusal is the only check. It reads the script's own calls, as the guard reads inline
code handed to an interpreter (`guard.bashscan`): it stops an honest mistake, not a script
built to get past it (`f = os.remove; f(p)` gets through, and always will).

Blender's own `unlink` (an object out of a collection) and `remove` (a data-block) are not
file calls and are left alone: `Path.unlink()` takes no argument, `collection.objects.
unlink(obj)` takes one, and `bpy.ops.action.unlink()` is Blender's. `Path.unlink(p)`, the
unbound form, is pathlib's. A star import (`from shutil import *`) counts as importing
every name below of that module.
"""

from __future__ import annotations

import ast

#: Functions that delete files, by module.
_DELETING = {
    "os": {"remove", "unlink", "rmdir", "removedirs", "truncate", "ftruncate"},
    "shutil": {"rmtree"},
    "send2trash": {"send2trash"},
}
#: Modules and functions that start another program. None: every call of the module.
_STARTING = {
    "subprocess": None,
    "webbrowser": None,
    "pty": {"spawn", "fork"},
    "os": {"system", "popen", "execl", "execle", "execlp", "execlpe", "execv", "execve",
           "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
           "spawnve", "spawnvp", "spawnvpe", "posix_spawn", "posix_spawnp", "startfile",
           "fork", "forkpty"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "multiprocessing": {"Process", "Pool"},
}
#: What a star import of a module whose every call counts brings in by name.
_STAR = {
    "subprocess": {"run", "call", "check_call", "check_output", "Popen", "getoutput",
                   "getstatusoutput"},
    "webbrowser": {"open", "open_new", "open_new_tab", "get"},
}
#: Blender's operators that hand a path or an address to another program.
_OPERATORS_STARTING = {"path_open", "url_open", "url_open_preset"}
#: The names pathlib's classes go by.
_PATH_CLASSES = {"Path", "PurePath", "PosixPath", "WindowsPath"}

DELETES = (
    "The script deletes files (`{call}`, line {line}), and the blender tool does not: "
    "nothing was run. Remove files with the shell tool (`rm`), where the person is asked "
    "or the file goes to the trash. To remove an object from the scene, use "
    "`kit.delete(obj)` or `bpy.data.objects.remove(obj)`."
)
STARTS = (
    "The script starts another program (`{call}`, line {line}), and the blender tool does "
    "not: nothing was run. Run commands with the shell tool, and keep the script to "
    "Blender's own Python."
)


def _chain(node: ast.AST) -> list[str]:
    """`os.path.join` as ["os", "path", "join"]; empty when it is not a plain name chain."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return []


def _star(module: str) -> set[str]:
    """The names a `from MODULE import *` brings in that a call is checked for."""
    names = set(_DELETING.get(module, ()))
    names |= _STARTING.get(module) or set()
    names |= _STAR.get(module, set())
    return names


def refusal(script: str) -> str | None:
    """Why this script is not run, or None. A script that does not parse is left for
    Blender to report."""
    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError):
        return None
    modules: dict[str, str] = {}
    functions: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                modules[alias.asname or root] = root
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            for alias in node.names:
                if alias.name == "*":
                    starred = _star(root)
                    functions.update({name: (root, name) for name in starred})
                    continue
                functions[alias.asname or alias.name] = (root, alias.name)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        chain = _chain(node.func)
        module, name = "", ""
        if len(chain) >= 2 and chain[0] in modules:
            module, name = modules[chain[0]], chain[-1]
        elif len(chain) == 1 and chain[0] in functions:
            module, name = functions[chain[0]]
        elif chain and chain[0] in {"os", "shutil", "subprocess"} and len(chain) >= 2:
            # Used without an import: the namespace a script runs in has none of them,
            # but the name says what was meant.
            module, name = chain[0], chain[-1]
        shown = ".".join(chain) or name
        if module in _DELETING and name in _DELETING[module]:
            return DELETES.format(call=shown, line=node.lineno)
        if module in _STARTING and (_STARTING[module] is None or name in _STARTING[module]):
            return STARTS.format(call=shown, line=node.lineno)
        if chain[:3] == ["bpy", "ops", "wm"] and chain[-1] in _OPERATORS_STARTING:
            return STARTS.format(call=shown, line=node.lineno)
        is_file_call = isinstance(node.func, ast.Attribute) and node.func.attr in {
            "unlink", "rmdir"
        }
        # pathlib's take no positional argument; Blender's `unlink(obj)` takes one, and
        # its operators (`bpy.ops.action.unlink()`) take none.
        if is_file_call and not node.args and chain[:1] != ["bpy"]:
            return DELETES.format(call=f".{node.func.attr}()", line=node.lineno)
        # `Path.unlink(p)`: the method called on the class, with the path as argument.
        if is_file_call and len(chain) >= 2 and chain[-2] in _PATH_CLASSES:
            return DELETES.format(call=shown, line=node.lineno)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "rmtree":
            return DELETES.format(call=".rmtree()", line=node.lineno)
    return None
