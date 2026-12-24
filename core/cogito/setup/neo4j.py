"""Neo4j provisioning.

Two kinds of install are supported, because the machine decides which one exists: a
**system** install from the distribution's package manager, or a **managed** one that
Cogito downloads and owns under its data directory. It needs no root and no third-party
package can break it.

A managed install is made in one of two places. The app's is a component of the catalog
(``finish_install``), on Linux, macOS and Windows: pinned by digest, with a Java of its own,
and its data in ``<data>/neo4j/data``, outside the program, so a new version or a failed
install never touches what the person has stored. ``cogito setup neo4j --version`` keeps the
older one: that version, checked against the digest its server publishes, run by the Java
already on the machine, its data inside it.

A system install is preferred when present: if the user already runs Neo4j, we use it.

Nothing here ever runs as root.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from cogito import procs
from cogito.config import paths, secrets
from cogito.errors import CogitoError
from cogito.setup.components import Artifact, platform_key
from cogito.setup.install import InstallFailed, classify, failure_text, fetch

DEFAULT_VERSION = "2026.08.1"
_DIST_URL = "https://dist.neo4j.org/neo4j-community-{version}-unix.tar.gz"

#: The component the app installs (`catalog.NEO4J`), and the capability it provides.
COMPONENT_ID = "neo4j"
CAPABILITY = "graph.store"

_FOLDER = f"neo4j-community-{DEFAULT_VERSION}"
_UNIX_ARCHIVE = Artifact(
    url=_DIST_URL.format(version=DEFAULT_VERSION),
    size_bytes=268775143,
    sha256="6e4bb155a4bd02a8a7a7e83a56aca70df1cd5d90ff4dd94b540f20f49f000084",
    entry=f"{_FOLDER}/bin/neo4j",
    archive="tgz",
)
#: Neo4j Community, by platform: the digests Neo4j publishes beside each file, read
#: 2026-12-23 and equal to what a GitHub runner of each system downloaded that day.
ARCHIVES: dict[str, Artifact] = {
    "linux-x64": _UNIX_ARCHIVE,
    "mac-arm64": _UNIX_ARCHIVE,
    "mac-x64": _UNIX_ARCHIVE,
    "win-x64": Artifact(
        url=f"https://dist.neo4j.org/{_FOLDER}-windows.zip",
        size_bytes=269311758,
        sha256="40f8a7f085d27b9429c329a6648830c1f3ddac8dd5a41857e3602b17e3a4a64b",
        entry=f"{_FOLDER}/bin/neo4j.bat",
        archive="zip",
    ),
}

#: The Java that runs it: Neo4j needs 21 or 25 (its manual's requirements, read 2026-12-23),
#: and few machines have one. Eclipse Temurin's JRE, pinned the same way.
JAVA_VERSION = "21.0.13.1+2"
_JAVA_URL = (
    "https://github.com/adoptium/temurin21-binaries/releases/download/"
    "jdk-21.0.13.1%2B2/OpenJDK21U-jre_{build}_hotspot_21.0.13.1_2.{kind}"
)


def _java(build: str, size: int, sha256: str, kind: str = "tar.gz") -> Artifact:
    return Artifact(
        url=_JAVA_URL.format(build=build, kind=kind), size_bytes=size, sha256=sha256,
        entry="", archive="zip" if kind == "zip" else "tgz",
    )


JAVA: dict[str, Artifact] = {
    "linux-x64": _java(
        "x64_linux", 52190567,
        "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0"),
    "mac-arm64": _java(
        "aarch64_mac", 47946379,
        "848feb1906c7de79de4f8391636042193fbd46eff86e26299506c4656f62c260"),
    "mac-x64": _java(
        "x64_mac", 41907486,
        "10cee6ba4cd83fd4613a3f0bb3ef9dddd68c68d5f3ccfcc7e456707c9e1eafe0"),
    "win-x64": _java(
        "x64_windows", 49108427,
        "e15ee1e54a5a3b38027a09cedfa87bc3348d7dd3ce50866dd3d9671d7fffc6c1", "zip"),
}
#: One figure for the card on every platform: the largest of them.
JAVA_BYTES = max(artifact.size_bytes for artifact in JAVA.values())

_WINDOWS = procs.IS_WINDOWS

SYSTEM_CONFIG = Path("/etc/neo4j/neo4j.conf")
SERVICE = "neo4j"

#: Capped so Neo4j cannot grow into the model server's memory. Measured 2026-12-12 on a copy
#: of the author's graph (702 MB of data and native indexes, 9,542 sessions, 217,259
#: messages), opening every session's messages and 60 full-text searches (cogito-lab
#: research/2026-12-12-rust-port/neo4j_ab.py, two runs each): 2 GB heap and 2 GB page cache
#: held 3,108 MB RSS and took 17.5 s; 1 GB each 2,090 MB and 16.2-16.4 s; 512 MB heap and a
#: 256 MB page cache 1,221-1,231 MB and 16.1-16.2 s. Neo4j's manual sets the heap's initial
#: and max sizes equal, to avoid a full collection when it grows, and sizes the page cache
#: at 1.2x the store for a server of its own; this one shares the machine, and the smaller
#: cache measured no slower on these reads. Writes were not measured.
RECOMMENDED_MEMORY: dict[str, str] = {
    "server.memory.heap.initial_size": "512m",
    "server.memory.heap.max_size": "512m",
    "server.memory.pagecache.size": "256m",
}

#: What `configure` wrote before 2026-12-12. A managed install still carrying exactly these
#: gets the current values the next time Cogito starts it (`ensure_running`).
_OLD_MEMORY: dict[str, str] = {
    "server.memory.heap.initial_size": "2g",
    "server.memory.heap.max_size": "2g",
    "server.memory.pagecache.size": "2g",
}

#: For the app's install, on top of the memory. Nothing here uses Neo4j's web page (port
#: 7474). By default it also reports its use to Neo4j and announces itself to the local
#: network every so often ("Fleet discovery broadcasts", its log); a store that is only this
#: person's does neither.
_COMPONENT_SETTINGS: dict[str, str] = {
    "server.http.enabled": "false",
    "dbms.usage_report.enabled": "false",
    "server.bolt.telemetry.enabled": "false",
    "server.fleet_discovery.enabled": "false",
}

#: An argument of Neo4j's settings file the app's install leaves out: it takes the whole heap
#: from the start, on a machine whose memory the model needs. Without it the server held 491
#: MB instead of 761 once up and 704 instead of 875 after 400 writes, which took as long
#: (measured 2026-12-23).
#: Its choice of garbage collector goes too, for the one below.
_LEFT_OUT = frozenset({"-XX:+AlwaysPreTouch", "-XX:+UseG1GC"})

#: And what it adds: Java's collector for small heaps, only its first compiler, and a heap
#: that starts small and gives back what it does not use. The store serves one person, and
#: every megabyte it holds is one the local model cannot. Measured 2026-12-24
#: on four cores with 1,500 messages of 250 words written one by one, then 200 full-text
#: searches and 200 sessions read back: 839 -> 369 MB held afterwards, 14.8 -> 13.5 s of
#: writes, 2.4 s of reads both times, 7.0 -> 6.6 s to start. The heap's limit stays.
_ADDED = (
    "-XX:+UseSerialGC",
    "-XX:MinHeapFreeRatio=10",
    "-XX:MaxHeapFreeRatio=25",
    "-XX:TieredStopAtLevel=1",
)
_FIRST_HEAP = "64m"

_CONFIG_MARKER = "# --- set by cogito ---"
_CHUNK = 1 << 20


class ProvisioningError(CogitoError):
    kind = "provisioning"


Kind = Literal["system", "managed", "none"]


@dataclass(frozen=True, slots=True)
class Install:
    """Where Neo4j is, however it got there."""

    kind: Kind
    home: Path | None = None
    version: str | None = None
    config_file: Path | None = None
    memory: dict[str, str] = field(default_factory=dict)
    #: The Java that came with it, and where its data is. None: the machine's Java, and
    #: the data inside ``home``.
    java_home: Path | None = None
    data: Path | None = None

    @property
    def present(self) -> bool:
        return self.kind != "none"

    @property
    def memory_is_capped(self) -> bool:
        return all(self.memory.get(key) for key in RECOMMENDED_MEMORY)

    def _script(self, name: str) -> Path:
        if self.kind == "managed" and self.home is not None:
            return self.home / "bin" / name
        return Path(shutil.which(name) or name)

    @property
    def neo4j(self) -> Path:
        return self._script("neo4j")

    @property
    def admin(self) -> Path:
        return self._script("neo4j-admin")


def managed_home(version: str = DEFAULT_VERSION) -> Path:
    return paths.data_dir() / "neo4j" / f"neo4j-community-{version}"


def _no_window() -> dict[str, Any]:
    """Keeps a Windows console from flashing over the app."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if _WINDOWS else {}


def component_dir(components_dir: Path | None = None) -> Path:
    return (components_dir or paths.components_dir()) / COMPONENT_ID / DEFAULT_VERSION


def ready_marker(components_dir: Path | None = None) -> Path:
    """Written last, and named by version: an install of another version is not ready."""
    return component_dir(components_dir).parent / f"ready-{DEFAULT_VERSION}.json"


def _component(components_dir: Path | None = None) -> Install:
    """The app's install, as it is laid out, whether or not it is finished."""
    base = component_dir(components_dir)
    home = base / _FOLDER
    java = base / "java"
    if (java / "Contents" / "Home").is_dir():  # how a Java for macOS is packed
        java = java / "Contents" / "Home"
    config_file = home / "conf" / "neo4j.conf"
    return Install(
        kind="managed",
        home=home,
        version=DEFAULT_VERSION,
        config_file=config_file,
        memory=_read_memory(config_file),
        java_home=java,
        data=base.parents[2] / "neo4j" / "data",
    )


def _run(command: list[str], *, env: dict[str, str] | None = None, timeout: int = 60) -> str:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, env=env,
            stdin=subprocess.DEVNULL, **_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def _read_memory(config_file: Path) -> dict[str, str]:
    """Read the limits actually in effect, ignoring commented-out defaults."""
    if not config_file.exists():
        return {}
    try:
        lines = config_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if (key := key.strip()) in RECOMMENDED_MEMORY:
            found[key] = value.strip()  # a later entry wins, as Neo4j itself does
    return found


def detect(version: str = DEFAULT_VERSION) -> Install:
    """Find Neo4j: the system's if it has one, otherwise ours, otherwise nothing."""
    if shutil.which("neo4j") and SYSTEM_CONFIG.exists():
        installed = _run(["pacman", "-Q", "neo4j-community"])
        match = re.search(r"\s(\S+)$", installed)
        return Install(
            kind="system",
            home=None,
            version=match.group(1) if match else "unknown",
            config_file=SYSTEM_CONFIG,
            memory=_read_memory(SYSTEM_CONFIG),
        )

    home = managed_home(version)
    config_file = home / "conf" / "neo4j.conf"
    if (home / "bin" / "neo4j").exists():
        return Install(
            kind="managed",
            home=home,
            version=version,
            config_file=config_file,
            memory=_read_memory(config_file),
        )

    if version == DEFAULT_VERSION and ready_marker().is_file():
        return _component()

    return Install(kind="none")


def archive_url(version: str = DEFAULT_VERSION) -> str:
    return _DIST_URL.format(version=version)


def download(
    version: str = DEFAULT_VERSION,
    *,
    destination: Path | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Fetch the distribution tarball and verify it against the published sha256.

    A 268 MB download that silently arrived half-complete would surface later as an
    obscure Java error, so the hash is checked before anything is extracted.
    """
    url = archive_url(version)
    target = destination or (paths.ensure(paths.cache_dir()) / f"neo4j-{version}.tar.gz")

    expected = ""
    try:
        response = httpx.get(f"{url}.sha256", timeout=30.0, follow_redirects=True)
        if response.status_code == 200:
            expected = response.text.strip().split()[0]
    except httpx.HTTPError:
        pass  # verified below only if the checksum was published

    digest = hashlib.sha256()
    partial = target.with_suffix(".part")
    try:
        with httpx.stream("GET", url, timeout=60.0, follow_redirects=True) as response:
            if response.status_code != 200:
                raise ProvisioningError(f"{url}: HTTP {response.status_code}")
            total = int(response.headers.get("content-length", 0))
            received = 0
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes(_CHUNK):
                    handle.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    if on_progress:
                        on_progress(received, total)
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        raise ProvisioningError(f"{url}: {exc}") from exc

    if expected and digest.hexdigest() != expected:
        partial.unlink(missing_ok=True)
        raise ProvisioningError(
            f"checksum mismatch for {url}: expected {expected}, got {digest.hexdigest()}"
        )

    partial.replace(target)
    return target


def extract(archive: Path, version: str = DEFAULT_VERSION) -> Path:
    """Unpack into the managed location, replacing any previous attempt."""
    home = managed_home(version)
    if home.exists():
        shutil.rmtree(home)
    paths.ensure(home.parent)

    with tempfile.TemporaryDirectory(dir=home.parent) as staging:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(staging, filter="data")
        roots = [entry for entry in Path(staging).iterdir() if entry.is_dir()]
        if len(roots) != 1:
            raise ProvisioningError(f"unexpected archive layout: {[r.name for r in roots]}")
        roots[0].replace(home)

    for script in ("neo4j", "neo4j-admin", "cypher-shell"):
        candidate = home / "bin" / script
        if candidate.exists():
            candidate.chmod(candidate.stat().st_mode | 0o111)
    return home


def configure(install: Install, memory: dict[str, str] | None = None) -> None:
    """Apply our settings as one marked block at the end of the config.

    Existing entries for the same keys are commented out first, because Neo4j warns about
    duplicate keys.
    """
    if install.config_file is None:
        raise ProvisioningError("no config file for this installation")

    settings = dict(memory or RECOMMENDED_MEMORY)
    if install.data is not None:
        settings.update(_COMPONENT_SETTINGS)
    text = install.config_file.read_text(encoding="utf-8")
    if _CONFIG_MARKER in text:
        text = text[: text.index(_CONFIG_MARKER)].rstrip() + "\n"

    pattern = re.compile(rf"^({'|'.join(re.escape(k) for k in settings)})=", re.MULTILINE)
    text = pattern.sub(r"#\g<0>", text)

    block = "\n".join(f"{key}={value}" for key, value in settings.items())
    install.config_file.write_text(f"{text}\n{_CONFIG_MARKER}\n{block}\n", encoding="utf-8")


def refresh_memory(install: Install) -> bool:
    """Move a managed install from the old limits to the current ones, before it starts.

    Only the exact block Cogito wrote before is replaced: a value the person set by hand is
    theirs. Returns whether the file changed.
    """
    if install.kind != "managed" or install.config_file is None:
        return False
    if install.memory != _OLD_MEMORY:
        return False
    try:
        text = install.config_file.read_text(encoding="utf-8")
    except OSError:
        return False
    if _CONFIG_MARKER not in text:
        return False
    try:
        configure(install)
    except (OSError, ProvisioningError):
        return False
    return True


def set_initial_password(install: Install, password: str) -> None:
    """Set the password. Only possible before the database is first started."""
    if install.kind != "managed":
        raise ProvisioningError(
            "a system installation needs root: "
            "sudo neo4j-admin dbms set-initial-password <password>"
        )
    asked = ["dbms", "set-initial-password", password]
    command: dict[str, Any]
    if install.data is not None:
        command = _java_command(install, "-Xmx128m", "org.neo4j.cli.AdminTool", *asked)
    else:
        command = {
            "args": [str(install.admin), *asked],
            "env": {**os.environ, "NEO4J_HOME": str(install.home)},
        }
    result = subprocess.run(
        **command, capture_output=True, text=True, errors="replace", timeout=120, **_no_window()
    )
    if result.returncode != 0:
        raise ProvisioningError(
            f"set-initial-password failed: {result.stderr.strip() or result.stdout.strip()}"
        )


# The app's install is started by its own Java and not by Neo4j's launcher (`bin/neo4j`),
# which fails for real people: it writes every one of its 230 jars, with its full path, into
# one command, more than Windows takes once the home folder's name is long, and it turns the
# letters of «Señor Pérez» into ``/u00F1``, then finds no settings there. It also stays beside
# the server on Windows with 195 MB, and there it needs an administrator to leave it in the
# background. (All seen on 2026-12-23.) These are the arguments it would have used.


def _java_command(install: Install, *arguments: str) -> dict[str, Any]:
    """`subprocess` arguments for a class of the app's install: from its own folder, so the
    jars go by a short name, which Java itself expands."""
    assert install.home is not None and install.java_home is not None
    home = str(install.home)
    env = {**os.environ, "NEO4J_HOME": home, "NEO4J_CONF": str(install.home / "conf")}
    for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"):
        env.pop(name, None)  # the person's, meant for their own Java
    if not _WINDOWS and "UTF-8" not in "".join(
        env.get(name, "") for name in ("LC_ALL", "LC_CTYPE", "LANG")
    ).upper().replace("UTF8", "UTF-8"):
        env["LC_ALL"] = "C.UTF-8"  # or Java cannot open a path with an accent
    java = install.java_home / "bin" / ("java.exe" if _WINDOWS else "java")
    return {
        "args": [str(java), "-classpath", "lib/*", *arguments],
        "cwd": home,
        "env": env,
        "stdin": subprocess.DEVNULL,
    }


def _server_arguments(install: Install) -> list[str]:
    assert install.home is not None and install.config_file is not None
    prefix = "server.jvm.additional="
    lines = install.config_file.read_text(encoding="utf-8").splitlines()
    asked = [line.removeprefix(prefix).strip() for line in lines if line.startswith(prefix)]
    return [
        *(argument for argument in asked if argument not in _LEFT_OUT),
        *_ADDED,
        f"-Xms{_FIRST_HEAP}",
        f"-Xmx{install.memory['server.memory.heap.max_size']}",
        "-Dfile.encoding=UTF-8",
        "org.neo4j.server.Neo4jCommunity",
        f"--home-dir={install.home}",
        f"--config-dir={install.home / 'conf'}",
    ]


def _pid_file(install: Install) -> Path:
    assert install.home is not None
    return install.home / "run" / "cogito.pid"


def _console_log(install: Install) -> Path:
    """What Java says when Neo4j cannot even start; its own log is beside it."""
    assert install.home is not None
    return install.home / "logs" / "console.log"


def _start_component(install: Install) -> str:
    log, pid_file = _console_log(install), _pid_file(install)
    for folder in (log.parent, pid_file.parent):
        folder.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as output:
        process = subprocess.Popen(
            **_java_command(install, *_server_arguments(install)),
            stdout=output,
            stderr=output,
            # It outlives this process, and the app.
            start_new_session=True,
            creationflags=procs.NEW_GROUP,
        )
    pid_file.write_text(f"{process.pid} {_started_at(process.pid)}", encoding="utf-8")
    return f"started ({process.pid})"


def _started_at(pid: int) -> str:
    """When a running process started, or empty: gone, or a zombie nobody has waited for."""
    if _WINDOWS:
        return procs.start_time(pid) if procs.alive(pid) else ""
    try:
        # After the name, which may hold anything: the state, and 19 fields on, the start.
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()
        return "" if fields[0] == "Z" else fields[19]
    except (OSError, IndexError):
        pass
    told = _run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], env={**os.environ, "LC_ALL": "C"})
    state, _, when = told.partition(" ")
    return "" if state.startswith("Z") else " ".join(when.split())


def _end(pid: int) -> None:
    """Asks it to leave and waits; on Windows it is ended at once, and Neo4j recovers from
    its own log."""
    if _WINDOWS:
        procs.terminate_trees([pid], grace=30.0)
        return
    for number, patience in ((signal.SIGTERM, 60.0), (signal.SIGKILL, 5.0)):
        with contextlib.suppress(OSError):
            os.kill(pid, number)
        deadline = time.monotonic() + patience
        while time.monotonic() < deadline:
            if not _started_at(pid):
                return
            time.sleep(0.1)


def _component_pid(install: Install) -> int | None:
    """The Neo4j Cogito started, if it still runs. Its start time goes with its number,
    which the system gives to another program later."""
    try:
        number, _, started = _pid_file(install).read_text(encoding="utf-8").partition(" ")
        pid = int(number)
    except (OSError, ValueError):
        return None
    return pid if started and _started_at(pid) == started else None


def start(install: Install) -> str:
    if install.kind != "managed":
        return f"systemctl start {SERVICE}    # needs root"
    if install.data is not None:
        return _start_component(install)
    result = subprocess.run(
        [str(install.neo4j), "start"],
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, "NEO4J_HOME": str(install.home)},
    )
    if result.returncode != 0:
        raise ProvisioningError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def stop(install: Install) -> str:
    if install.kind != "managed":
        return f"systemctl stop {SERVICE}    # needs root"
    if install.data is not None:
        pid = _component_pid(install)
        if pid is None:
            return "not running"
        _end(pid)
        return "stopped"
    result = subprocess.run(
        [str(install.neo4j), "stop"],
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, "NEO4J_HOME": str(install.home)},
    )
    return result.stdout.strip() or result.stderr.strip()


def is_running(install: Install) -> bool:
    if install.kind == "system":
        return _run(["systemctl", "is-active", SERVICE]) == "active"
    if install.kind == "managed" and install.home is not None:
        if install.data is not None:
            return _component_pid(install) is not None
        output = _run(
            [str(install.neo4j), "status"],
            env={**os.environ, "NEO4J_HOME": str(install.home)},
        )
        return "is running" in output.lower()
    return False


# ---------------------------------------------------------------------------
# The app's install: a component (`catalog.NEO4J`)
# ---------------------------------------------------------------------------


def finish_install(
    components_dir: Path | None = None,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    platform: str | None = None,
    today: Callable[[], date] = date.today,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    """After Neo4j is unpacked: its Java, its settings and its password. Starting it is
    `ensure_running`'s, as on every later day. Raises `InstallFailed`."""
    key = platform or platform_key()
    java = JAVA.get(key or "")
    base = component_dir(components_dir)
    if java is None or not (base / ARCHIVES[key].entry).is_file():
        raise InstallFailed("other", "Neo4j is not unpacked")
    ready_marker(components_dir).unlink(missing_ok=True)
    before = ARCHIVES[key].size_bytes
    total = before + JAVA_BYTES

    def progress(got: int, _size: int) -> None:
        if on_progress is not None:
            on_progress(before + got, total)

    staging = base.parent / f".download-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        downloaded = staging / "java"
        fetch(java, downloaded, opener=opener, on_progress=progress)
        _unpack_java(java, downloaded, base / "java", staging)
        install = _component(components_dir)
        configure(install)
        install = _component(components_dir)  # with the memory just written
        _set_aside_locked_data(install)
        _link_data(install)
        _give_password(install)
    except InstallFailed:
        raise
    except ProvisioningError as exc:
        raise InstallFailed("other", str(exc)) from exc
    except (OSError, subprocess.SubprocessError, CogitoError) as exc:
        raise InstallFailed(classify(exc), failure_text(exc)) from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    ready_marker(components_dir).write_text(
        json.dumps({"version": DEFAULT_VERSION, "java": JAVA_VERSION,
                    "installed_at": today().isoformat()}),
        encoding="utf-8",
    )


def _unpack_java(artifact: Artifact, archive: Path, target: Path, staging: Path) -> None:
    """The archive's one top folder becomes ``target``. A Java's licences are links inside
    it, which tarfile's ``data`` filter allows and `install._untar` does not."""
    tree = staging / "tree"
    try:
        if artifact.archive == "zip":
            with zipfile.ZipFile(archive) as packed:
                packed.extractall(tree)  # drops absolute names and ``..``
        else:
            with tarfile.open(archive, "r:gz") as packed:
                packed.extractall(tree, filter="data")
    except (tarfile.TarError, zipfile.BadZipFile, EOFError) as exc:
        raise InstallFailed("other", f"Java cannot be unpacked: {exc}") from exc
    tops = [entry for entry in tree.iterdir() if entry.is_dir()]
    if len(tops) != 1:
        raise InstallFailed("other", "Java's archive is not one folder")
    if target.exists():
        shutil.rmtree(target)
    tops[0].replace(target)


def _link_data(install: Install) -> None:
    """Neo4j's ``data`` folder is a link to the one outside it. A path in its settings would
    say so too, but it reads no letter outside ASCII there."""
    assert install.home is not None and install.data is not None
    paths.ensure(install.data)
    link = install.home / "data"
    if link.is_symlink() or link.is_junction():
        link.unlink()
    elif link.exists():
        shutil.rmtree(link)  # the archive's, with nothing in it
    if _WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(install.data), str(link))  # a symlink needs a privilege
    else:
        link.symlink_to(install.data, target_is_directory=True)


def _has_store(install: Install) -> bool:
    assert install.data is not None
    return (install.data / "dbms" / "auth.ini").exists() or (
        install.data / "databases" / "system"
    ).exists()


def _set_aside_locked_data(install: Install) -> None:
    """A store whose password is gone cannot be opened by anybody. It is moved, never
    deleted, and the journals fill the new one."""
    assert install.data is not None
    if _has_store(install) and not secrets.get("neo4j", "password"):
        install.data.rename(install.data.with_name(f"data-{int(time.time())}"))


def _give_password(install: Install) -> None:
    """A new store gets a password of its own, kept in ``secrets.toml``."""
    import secrets as stdlib_secrets

    if _has_store(install):
        return
    # Hexadecimal: one that began with a dash would read as an option.
    chosen = stdlib_secrets.token_hex(24)
    set_initial_password(install, chosen)
    secrets.set_("neo4j", "password", chosen)


def missing_steps(install: Install) -> list[str]:
    """What still stands between here and a usable graph."""
    if not install.present:
        return ["run: cogito setup neo4j"]
    steps: list[str] = []
    if not install.memory_is_capped:
        steps.append("run: cogito setup neo4j --configure-only")
    if not is_running(install):
        steps.append(
            f"start it: {install.neo4j} start"
            if install.kind == "managed"
            else f"sudo systemctl enable --now {SERVICE}"
        )
    return steps


EnsureState = Literal["up", "started", "absent", "unmanaged", "failed"]


@dataclass(frozen=True, slots=True)
class Ensured:
    """What `ensure_running` found or did. ``detail`` is a short reason, empty when fine."""

    state: EnsureState
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state in ("up", "started")


def bolt_port_open(uri: str, timeout: float = 1.0) -> bool:
    """Whether the Bolt port accepts a TCP connection. No driver, no login."""
    parsed = urlparse(uri)
    if not parsed.hostname:
        return False
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 7687), timeout=timeout):
            return True
    except OSError:
        return False


def _why_it_ended(install: Install) -> str:
    assert install.home is not None
    for log in (install.home / "logs" / "neo4j.log", _console_log(install)):
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        errors = [line for line in lines if "ERROR" in line or "rror:" in line]
        if errors:
            return errors[-1].strip()[-400:]
    return "Neo4j ended as it started"


def ensure_running(
    install: Install,
    *,
    ready: Callable[[], bool],
    wait_seconds: float = 90.0,
    poll_seconds: float = 1.0,
    start_fn: Callable[[Install], str] | None = None,
    running_fn: Callable[[Install], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Ensured:
    """Bring a managed Neo4j up if it is installed and down, then wait until ``ready``.

    Only the desktop app asks for this (`cogito graph up`): nothing restarts Neo4j after a
    reboot, and `chat` and the benchmark must never start it. A system install needs root,
    so it is reported, not started. Never raises: a failure is a state the window shows.
    """
    if ready():
        return Ensured("up")
    if not install.present:
        return Ensured("absent", "Neo4j is not installed")
    if install.kind != "managed":
        return Ensured("unmanaged", f"a system Neo4j: sudo systemctl start {SERVICE}")

    start_it = start_fn or start
    is_up = running_fn or is_running
    try:
        if not is_up(install):
            refresh_memory(install)
            start_it(install)
    except (CogitoError, OSError, subprocess.SubprocessError) as exc:
        return Ensured("failed", str(exc) or exc.__class__.__name__)

    deadline = clock() + wait_seconds
    while clock() < deadline:
        if ready():
            return Ensured("started")
        if install.data is not None and not is_up(install):
            return Ensured("failed", _why_it_ended(install))
        sleep(poll_seconds)
    if ready():
        return Ensured("started")
    return Ensured("failed", f"Bolt did not open within {wait_seconds:g} s")
