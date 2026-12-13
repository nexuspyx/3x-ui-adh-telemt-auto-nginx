# Подготовка проверенных релизов. Сборка 13:47.13.12.2026
prepare_fork_releases() (
    local directory="${1:-}" arch="${2:-}" panel_version="${3:-}" suffix
    local stage component repo filename requested endpoint metadata release tag digest archive
    case "$arch" in
        amd64) suffix=x86_64 ;;
        arm64) suffix=aarch64 ;;
        *) printf 'Release staging: unsupported architecture %s.\n' "$arch" >&2; return 1 ;;
    esac

    umask 077
    if ! python3 - "$directory" <<'PY_STAGE'
from pathlib import Path
import os
import stat
import sys

directory = Path(sys.argv[1])
try:
    if not directory.is_absolute():
        raise ValueError("expected an absolute directory")
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("expected an existing private, owned directory")
    (directory / "releases").mkdir(mode=0o700)
except (OSError, ValueError) as error:
    sys.exit(str(error))
PY_STAGE
    then
        printf 'Release staging: could not create the private releases directory.\n' >&2
        return 1
    fi
    stage="$directory/releases"

    while IFS=' ' read -r component repo filename requested; do
        endpoint=latest
        if [[ -n "$requested" ]]; then
            [[ "$requested" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
                echo "$component: неверный тег стабильного релиза." >&2
                return 1
            }
            endpoint="tags/$requested"
        fi
        metadata="$stage/$component.json"
        if ! curl -q -fsSL --proto '=https' --proto-redir '=https' \
            --retry 3 --connect-timeout 10 --max-time 30 --output "$metadata" \
            "https://api.github.com/repos/$repo/releases/$endpoint"; then
            echo "$component: не удалось получить данные релиза." >&2
            return 1
        fi
        if ! release=$(python3 - "$metadata" "$filename" "$requested" <<'PY_RELEASE'
import json
import re
import sys

path, filename, requested = sys.argv[1:]
with open(path) as source:
    data = json.load(source)
tag = data.get("tag_name", "")
if (data.get("draft") is not False or data.get("prerelease") is not False
        or not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag)
        or (requested and tag != requested)):
    sys.exit("Ожидался стабильный релиз.")
matches = [a for a in data["assets"] if a["name"] == filename and a["state"] == "uploaded"]
if len(matches) != 1 or not re.fullmatch("sha256:[a-f0-9]{64}", matches[0].get("digest") or ""):
    sys.exit(f"Нет однозначного архива с SHA-256 для {filename}.")
print(tag, matches[0]["digest"][7:])
PY_RELEASE
        ); then
            echo "$component: проверка метаданных релиза не пройдена." >&2
            return 1
        fi
        read -r tag digest <<< "$release"
        echo "$component: $tag ($arch)"
        archive="$stage/$component.tar.gz"
        if ! curl -q -fsSL --proto '=https' --proto-redir '=https' \
            --retry 3 --retry-max-time 240 --connect-timeout 15 --max-time 180 \
            --output "$archive" "https://github.com/$repo/releases/download/$tag/$filename"; then
            printf '%s release: download failed.\n' "$component" >&2
            return 1
        fi
        python3 - "$archive" "$stage" "$component" "$arch" "$digest" <<'PY_ARCHIVE' || return 1
import hashlib
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile

archive, stage, component, arch, expected = sys.argv[1:]
stage = Path(stage)
required = tuple(map(PurePosixPath, {
    "x-ui": ("x-ui/x-ui", "x-ui/x-ui.sh", "x-ui/x-ui.service.debian", f"x-ui/bin/xray-linux-{arch}"),
    "AdGuardHome": ("AdGuardHome/AdGuardHome",),
    "telemt": ("telemt",),
    "telemt-panel": ("telemt-panel",),
}[component]))

try:
    with open(archive, "rb") as package:
        digest = hashlib.sha256()
        for chunk in iter(lambda: package.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != expected:
            sys.exit(f"{component} release: SHA-256 verification failed.")
        package.seek(0)

        with tarfile.open(fileobj=package, mode="r:gz") as contents:
            members = {}
            for member in contents:
                path = PurePosixPath(member.name)
                # В стабильных архивах панели имя бинарника включает архитектуру.
                if component == "telemt-panel":
                    cpu = {"amd64": "x86_64", "arm64": "aarch64"}[arch]
                    if member.name == f"telemt-panel-{cpu}-linux":
                        path = PurePosixPath(component)
                if (not path.parts or path.is_absolute() or ".." in path.parts
                        or path.parts[0] != component or "\0" in member.name):
                    raise ValueError(f"unsafe archive path {member.name!r}")
                if path in members:
                    raise ValueError(f"duplicate archive member {str(path)!r}")
                if (member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                        or member.issparse()):
                    raise ValueError(f"unsupported archive member type for {str(path)!r}")
                members[path] = member

            for path in members:
                for parent in path.parents:
                    if parent in members and not members[parent].isdir():
                        raise ValueError(f"archive member parent is not a directory: {str(parent)!r}")
            for path in required:
                member = members.get(path)
                if member is None or not member.isfile() or member.size <= 0:
                    raise ValueError(f"missing regular release file {str(path)!r}")

            # Write the validated paths without restoring ownership, archive modes or links.
            selected = members if component == "x-ui" else required
            for path in selected:
                member = members[path]
                target = stage / (path if component == "x-ui" else path.name)
                if member.isdir():
                    target.mkdir(mode=0o700, parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with contents.extractfile(member) as payload, target.open("xb") as output:
                    shutil.copyfileobj(payload, output)
                if member.mode & 0o111 or target.name == component:
                    target.chmod(0o700)
except (EOFError, OSError, ValueError, tarfile.TarError) as error:
    sys.exit(f"{component} release: archive validation or extraction failed: {error}")
PY_ARCHIVE
    done <<EOF
x-ui MHSanaei/3x-ui x-ui-linux-$arch.tar.gz $panel_version
AdGuardHome AdguardTeam/AdGuardHome AdGuardHome_linux_$arch.tar.gz ${AGH_VERSION:-}
telemt telemt/telemt telemt-$suffix-linux-musl.tar.gz ${TELEMT_VERSION:-}
telemt-panel amirotin/telemt_panel telemt-panel-$suffix-linux-musl.tar.gz ${TELEMT_PANEL_VERSION:-}
EOF
)
