"""A script the `blender` tool will not run: one that deletes files or starts programs.

The tool runs the model's Python inside Blender, where the guard's shell rules do not
reach. On Linux the process is confined by bubblewrap (`program.confined`); this refusal
is the part that holds on every system. It reads the script's own calls, as the guard
reads inline code handed to an interpreter (`guard.bashscan`): it stops an honest mistake,
not a script built to get past it.

Blender's own `unlink` (an object out of a collection) and `remove` (a data-block) are not
file calls and are left alone: `Path.unlink()` takes no argument, `collection.objects.
unlink(obj)` takes one.
"""

from __future__ import annotations

import ast

#: Functions that delete files, by module.
_DELETING = {
    "os": {"remove", "unlink", "rmdir", "removedirs", "truncate"},
    "shutil": {"rmtree"},
    "send2trash": {"send2trash"},
}
#: Modules and functions that start another program.
_STARTING = {
    "subprocess": None,
    "pty": {"spawn"},
    "os": {"system", "popen", "execl", "execle", "execlp", "execlpe", "execv", "execve",
           "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
           "spawnve", "spawnvp", "spawnvpe", "posix_spawn", "posix_spawnp", "startfile"},
}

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
        # pathlib's take no positional argument; Blender's `unlink(obj)` takes one.
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in {"unlink", "rmdir"}
            and not node.args
        ):
            return DELETES.format(call=f".{node.func.attr}()", line=node.lineno)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "rmtree":
            return DELETES.format(call=".rmtree()", line=node.lineno)
    return None
