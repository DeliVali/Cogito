"""Every text the terminal shows, in one place: Spanish and impersonal, buttons in the
infinitive, no first person (the rules are the app's, `TEXTOS.md` in the design work). The
commands and what each does are the app's too (`desktop/src/renderer/commands-view.js`), with
the few a terminal needs besides.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    text: str
    #: What goes after the name, "" for nothing.
    argument: str = ""
    #: It cannot run without it.
    needs: bool = False


COMMANDS = (
    Command("new", "Iniciar una sesión"),
    Command("resume", "Abrir una sesión anterior"),
    Command("rewind", "Volver a un punto anterior"),
    Command("compact", "Compactar el contexto"),
    Command("context", "Ver el uso del contexto"),
    Command("usage", "Ver tokens y gasto"),
    Command("btw", "Hacer una pregunta aparte", "pregunta", True),
    Command("build", "Desarrollar una tarea", "tarea", True),
    Command("research", "Investigar un tema", "tema", True),
    Command("plan", "Planificar sin hacer cambios", "tarea"),
    Command("goal", "Definir un objetivo", "objetivo", True),
    Command("diff", "Ver los cambios"),
    Command("audit", "Revisar los cambios con el Verificador"),
    Command("init", "Crear las instrucciones del proyecto"),
    Command("memory", "Editar las instrucciones del proyecto"),
    Command("image", "Generar imágenes", "descripción", True),
    Command("video", "Generar un video", "descripción", True),
    Command("3d", "Generar un modelo 3D", "descripción", True),
    Command("audio", "Generar música o efectos", "descripción", True),
    Command("voice", "Convertir texto en voz", "texto", True),
    Command("model", "Cambiar de modelo", "nombre"),
    Command("roles", "Elegir el modelo de cada puesto"),
    Command("connect", "Conectar un servicio"),
    Command("mcp", "Administrar servidores MCP"),
    Command("auto", "Permitir sin preguntar"),
    Command("doctor", "Comprobar la instalación"),
    Command("export", "Guardar la conversación en un archivo"),
    Command("help", "Ver los comandos y los atajos"),
    Command("exit", "Salir"),
)
BY_NAME = {command.name: command for command in COMMANDS}

#: The names people bring from Claude Code, Codex and Hermes.
ALIASES = {
    "clear": "new",
    "reset": "new",
    "undo": "rewind",
    "login": "connect",
    "keys": "connect",
    "compress": "compact",
    "cost": "usage",
    "status": "doctor",
    "commands": "help",
    "review": "audit",
    "models": "roles",
    "img": "image",
    "music": "audio",
    "say": "voice",
    "sessions": "resume",
    "continue": "resume",
    "quit": "exit",
    "q": "exit",
    "yolo": "auto",
    "permissions": "auto",
    "?": "help",
}

#: What each media command asks for: the place that makes it and the message sent.
MAKES = {
    "image": ("image", "Genera una imagen: {}"),
    "video": ("video", "Genera un video: {}"),
    "3d": ("model3d", "Genera un modelo 3D: {}"),
    "audio": ("audio", "Genera este audio: {}"),
    "voice": ("voice", "Genera un archivo de voz que diga: {}"),
}

#: What `/init` asks the model, in English like every instruction the harness writes
#: (`desktop/src/renderer/commands-view.js` holds the same one).
INIT_PROMPT = "\n".join(
    (
        "Write AGENTS.md at the project root: what a coding agent new to this repository must know "
        "and cannot see at a glance.",
        "First read what is there: the README, the build and package files, the CI configuration, "
        "and enough code to know the structure. If AGENTS.md or CLAUDE.md exists, improve it "
        "instead of starting over.",
        "Include the exact commands to build, run, lint and test (and to run a single test), "
        "checked against the files; the architecture in a few lines; and conventions the code "
        "follows that a newcomer would get wrong.",
        "Leave out what any developer knows, file listings and generic advice. Keep it under 80 "
        "lines. Write it in the language the README uses.",
    )
)
PLAN_GO = "Haz el plan."
FIX = "Corrige lo que encontró el Verificador."

#: name -> while it runs, once it did, when it did not. The app's own (`strings.js`).
VERBS = {
    "read": ("Leyendo", "Leyó", "No pudo leer"),
    "edit": ("Editando", "Editó", "No editó"),
    "write": ("Escribiendo", "Escribió", "No escribió"),
    "shell": ("Ejecutando", "Ejecutó", "No se ejecutó"),
    "grep": ("Buscando", "Buscó", "No pudo buscar"),
    "glob": ("Buscando archivos", "Buscó archivos", "No pudo buscar archivos"),
    "recall": (
        "Buscando en la conversación",
        "Buscó en la conversación",
        "No pudo buscar en la conversación",
    ),
    "ask": (
        "Consultando los documentos",
        "Consultó los documentos",
        "No pudo consultar los documentos",
    ),
    "ask_document": (
        "Consultando el documento",
        "Consultó el documento",
        "No pudo consultar el documento",
    ),
    "check": ("Revisando", "Revisó", "No pudo revisar"),
    "web_search": ("Buscando en la web:", "Buscó en la web:", "No se pudo buscar en la web:"),
    "web_fetch": ("Leyendo:", "Leyó:", "No se pudo leer:"),
    "mcp_find": ("Buscando herramientas:", "Buscó herramientas:", "No pudo buscar herramientas:"),
    "skill": ("Cargando una habilidad", "Cargó una habilidad", "No pudo cargar la habilidad"),
    "delegate": ("Subagente:", "Subagente investigó:", "El subagente no terminó:"),
    "todo": (
        "Actualizando la lista de tareas",
        "Actualizó la lista de tareas",
        "No pudo actualizar la lista de tareas",
    ),
    "artifact": ("Publicando", "Publicó", "No pudo publicar"),
    "build": ("Compilando", "Compiló", "Compiló"),
    "tests": ("Corriendo las pruebas:", "Corrió las pruebas:", "Corrió las pruebas:"),
    "blender": ("Blender:", "Blender:", "Blender falló:"),
    "godot": ("Godot", "Godot", "Godot falló"),
    "video": ("OpenShot:", "OpenShot:", "OpenShot falló:"),
    "aseprite": ("Aseprite:", "Aseprite:", "Aseprite falló:"),
    "lmms": ("LMMS:", "LMMS:", "LMMS falló:"),
    "flstudio": ("FL Studio:", "FL Studio:", "FL Studio falló:"),
}
OTHER_VERB = ("Usando", "Usó", "No pudo usar")

ROLES = {
    "architect": "Arquitecto",
    "researcher": "Investigador",
    "implementer": "Implementador",
    "verifier": "Verificador",
    "image": "Imágenes",
    "video": "Video",
    "model3d": "3D",
    "audio": "Audio",
    "voice": "Voz",
}
MODES = {"research": "Investigación", "build": "Desarrollo"}
PARTS = {
    "system": "Instrucciones de Cogito",
    "project": "Instrucciones del proyecto",
    "tools": "Herramientas",
    "results": "Resultados de herramientas",
    "conversation": "Conversación",
}

#: What a provider's failure was, by its category (`errors.classify`).
FAILURES = {
    "context_overflow": "El mensaje no cabe en el contexto del modelo. Cambiar de modelo con "
    "/model o compactar con /compact.",
    "auth": "{} rechazó la clave. Revisarla con /connect.",
    "model_gone": "{} ya no ofrece este modelo. Elegir otro con /model.",
    "spend_cap": "{} detuvo el servicio por límite de gasto o falta de saldo.",
    "user_spend_limit": "Se alcanzó el límite de gasto definido en {}.",
    "rate_limit": "{} pidió esperar por exceso de peticiones.",
    "timeout": "{} no respondió.",
    "overloaded": "{} está saturado.",
}
FAILURE = "{} respondió con un error."

STOPS = {
    "user_interrupt": "Detenido",
    "max_steps": "Se detuvo en el límite de pasos",
    "wall_clock": "Se acabó el tiempo",
    "token_budget": "Se acabó el presupuesto de tokens",
    "consecutive_tool_errors": "Las últimas acciones fallaron",
    "no_progress": "Se detuvo sin avanzar",
    "output_limit": "Se cortó la respuesta",
    "provider_failure": "Falló el servicio del modelo",
    "app_closed": "Se cortó al cerrar",
    "rewound": "Se cortó al volver atrás",
}
STOPPED = "Se detuvo antes de terminar"

#: The actions the guard asks about whose question is not about files (`decisions.js`).
INSTALLS = {
    "install_packages": "¿Instalar paquetes del sistema?",
    "upgrade_system": "¿Actualizar todo el sistema?",
    "install_aur": "¿Instalar paquetes de AUR?",
}
RECOVERY = {
    "trash": "va a la papelera",
    "none": "no se puede deshacer",
    "kept": "no se borra nada",
}

BUSY = "Hay una tarea en curso. Disponible cuando termine o se detenga."
FAILED = "No se pudo hacer."
HELD = "La sesión está abierta en otra ventana de Cogito."
ELSEWHERE = "La última sesión está abierta en otra ventana de Cogito. Esta es nueva."
#: The core's own words for what a person can meet, by its ``error``.
ERRORS = {
    "graph unavailable": "El almacén de contexto no está disponible. "
    "/doctor revisa la instalación.",
    "offline": "Cogito no responde.",
    "rewind point not found": "Ese punto ya no existe.",
    "conversation moved on": "Ya no se puede rehacer: la conversación siguió.",
    "already redone": "Ya se rehizo.",
}
NO_MODEL = "Falta un modelo. /connect agrega uno."
#: How much the model thinks before it answers (`POST /turns`'s ``thinking``).
THINKING = {"off": "No", "normal": "Normal", "long": "Más", "free": "Sin límite"}

ALLOW, DENY, CANCEL = "Permitir", "Rechazar", "Cancelar"

SHORTCUTS = (
    ("Enter", "Enviar"),
    ("Alt+Enter, Ctrl+J", "Agregar una línea"),
    ("Esc", "Detener el trabajo"),
    ("Shift+Tab", "Alternar entre normal, automático y plan"),
    ("Tab", "Completar un comando o un archivo"),
    ("↑ ↓", "Recorrer los mensajes anteriores"),
    ("Ctrl+O", "Abrir el último resultado completo"),
    ("Ctrl+G", "Escribir el mensaje en el editor"),
    ("@archivo", "Adjuntar un archivo"),
    ("!comando", "Ejecutar un comando propio"),
    ("Ctrl+C dos veces, Ctrl+D", "Salir"),
)


def plain(text: str) -> str:
    """Without accents or capitals, as people type when they search."""
    split = unicodedata.normalize("NFD", text.lower())
    return "".join(mark for mark in split if not unicodedata.combining(mark))


_COMMAND = re.compile(r"^/([a-z0-9?][a-z0-9-]*)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)


def parse(text: str, skills: tuple[str, ...] = ()) -> tuple[str, str, str] | None:
    """A message read as a command: ``(kind, name, argument)`` with kind ``command``,
    ``skill`` or ``unknown``; None for an ordinary message (a path, say)."""
    found = _COMMAND.match(text.strip())
    if not found:
        return None
    word, argument = found[1].lower(), (found[2] or "").strip()
    name = ALIASES.get(word, word)
    if name in BY_NAME:
        return "command", name, argument
    for skill in skills:
        if skill.lower() == word:
            return "skill", skill, argument
    return None if argument else ("unknown", word, "")


def matches(partial: str, skills: tuple[tuple[str, str], ...] = ()) -> list[tuple[str, str, str]]:
    """What the list under the message shows for a name being typed: ``(name, argument,
    text)``: names first, then the other names people use, then a word of the description."""
    word = plain(partial)
    ranked: list[tuple[int, int, Command]] = []
    for order, command in enumerate(COMMANDS):
        if command.name.startswith(word):
            rank = 0
        elif any(to == command.name and other.startswith(word) for other, to in ALIASES.items()):
            rank = 1
        elif len(word) > 1 and any(said.startswith(word) for said in plain(command.text).split()):
            rank = 2
        else:
            continue
        ranked.append((rank, order, command))
    found = [(c.name, c.argument, c.text) for _, _, c in sorted(ranked, key=lambda r: r[:2])]
    found.extend((name, "", text) for name, text in skills if word in plain(name))
    return found


def count(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"


def elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole} s" if whole < 60 else f"{whole // 60} min {whole % 60:02d} s"


def size(count_bytes: int | None) -> str:
    if not count_bytes:
        return ""
    value = count_bytes / 1_000_000
    return f"{value / 1000:.1f} GB" if value >= 1000 else f"{value:.0f} MB"
