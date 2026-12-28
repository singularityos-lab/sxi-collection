#!/usr/bin/env python3

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import gate

HERE = Path(__file__).resolve().parent
ARCHES = ("amd64", "arm64")
REPOSITORY = "singularityos-lab/sxi-collection"
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$")


def load(path: Path):
    return json.loads(path.read_text())


def wanted(names: str) -> list[dict]:
    apps = load(HERE / "apps.json")
    chosen = set(names.split())
    unknown = chosen - {app["id"] for app in apps}
    if unknown:
        raise SystemExit(f"unknown applications: {' '.join(sorted(unknown))}")
    return [app for app in apps if not chosen or app["id"] in chosen]


def arches(app: dict) -> list[str]:
    chosen = app.get("arches", list(ARCHES))
    unknown = set(chosen) - set(ARCHES)
    if unknown:
        raise SystemExit(f"{app['id']}: unknown arches {' '.join(sorted(unknown))}")
    return chosen


def kind(app: dict) -> str:
    if "foundation" in app:
        return "prebuilt"
    return "guest" if "guest" in app else "meson"


def with_framework(apps: list[dict]) -> list[dict]:
    """Adds the libraries that the chosen Foundation applications share."""
    if not any("foundation" in app for app in apps):
        return apps
    framework = load(HERE / "payloads.json")["framework"]
    return [{**framework, "arches": ["amd64"], "foundation": {}}, *apps]


def matrix(args: argparse.Namespace) -> None:
    apps = with_framework(wanted(args.apps))
    include = [
        {"id": app["id"], "arch": arch, "kind": kind(app)} for app in apps for arch in arches(app)
    ]
    print("matrix=" + json.dumps({"include": include}, separators=(",", ":")))
    print("guest=" + str(any(kind(app) == "guest" for app in apps)).lower())


def select(args: argparse.Namespace) -> None:
    sdk = load(HERE / "sdk.json")
    references = {}
    for arch in ARCHES:
        build = load(args.refs / arch / "manifest.json")["product_build"]
        if not build.isalnum():
            raise SystemExit(f"invalid stable build {build!r}")
        target = sdk["arches"][arch]["target"]
        references[arch] = (
            load(args.refs / arch / f"sdk-abi-{target}.json"),
            gate.Stable(args.refs / arch / "files.json", HERE / "abi" / f"{build}.json"),
        )

    results = []
    framework: Path | None = None
    for app in with_framework(wanted(args.apps)):
        for arch in arches(app):
            built = args.built / f"payload-{app['id']}-{arch}"
            result = {"id": app["id"], "name": app["name"], "repo": app["repo"],
                      "commit": app["commit"], "arch": arch, "status": "failed"}
            for field in ("summary", "description"):
                if field in app:
                    result[field] = app[field]
            if "guest" in app:
                result["image"] = app["guest"]["image"]
                result["state_schema"] = app["guest"]["state_schema"]
                if "min_os" in app["guest"]:
                    result["min_os"] = app["guest"]["min_os"]
            if "foundation" in app:
                result["min_os"] = load(HERE / "payloads.json")["min_os"]
            results.append(result)
            if not (built / "payload.tar").is_file():
                continue
            payload = args.work / app["id"] / arch
            payload.mkdir(parents=True)
            with tarfile.open(built / "payload.tar") as archive:
                archive.extractall(payload, filter="data")
            info = load(built / "info.json")
            version = info["version"]
            if not VERSION.match(version):
                raise SystemExit(f"{app['id']}: invalid version {version!r}")
            result["version"] = version
            if "categories" in app:
                result["categories"] = app["categories"]
                result["image"] = info["image"]
                framework = payload
            if "foundation" in app:
                required = (payload / "share/sxi/requires").read_text().split() if payload != framework else []
                if payload != framework and required != [load(HERE / "payloads.json")["framework"]["id"]]:
                    raise SystemExit(f"{app['id']}: built against other shared libraries: {required}")
                shared = framework if payload != framework else None
                result.update(gate.check(payload, references[arch][0], None, shared))
            else:
                result.update(gate.check(payload, *references[arch]))

    (args.work / "selection.json").write_text(json.dumps(results, indent=2) + "\n")
    print("| Application | Arch | Result | Missing |")
    print("| --- | --- | --- | --- |")
    for result in results:
        missing = result.get("broken") or result.get("absent") or []
        shown = ", ".join(missing[:4])
        if len(missing) > 4:
            shown += f" and {len(missing) - 4} more"
        print(f"| {result['id']} | {result['arch']} | {result['status']} | {shown} |")


def run(*command, output: Path | None = None) -> None:
    command = [str(part) for part in command]
    if output is None:
        subprocess.run(command, check=True)
        return
    with output.open("w") as stream:
        subprocess.run(command, check=True, stdout=stream)


def sign(args: argparse.Namespace) -> None:
    index = args.collection / "index2.json"
    if not index.is_file():
        index = args.collection / "index.json"
    highest: dict[str, int] = {}
    for app in load(index)["apps"]:
        highest[app["id"]] = max((r["sequence"] for r in app["releases"]), default=0)
    for tag in args.tags.read_text().split():
        app_id, _, sequence = tag.rpartition("-")
        if app_id in highest and sequence.isdigit():
            highest[app_id] = max(highest[app_id], int(sequence))

    args.out.mkdir(parents=True)
    signed_index = args.work / "index.json"
    shutil.copyfile(index, signed_index)
    released = []
    for result in load(args.work / "selection.json"):
        if result["status"] != "compatible":
            continue
        app_id, arch = result["id"], result["arch"]
        payload = args.work / app_id / arch
        if "image" in result:
            image_path = result["image"]
        else:
            names = sorted(path.name for path in (payload / "bin").iterdir())
            image_path = "bin/" + (result["repo"] if result["repo"] in names else names[0])
        sequence = highest.get(app_id, 0) + 1
        highest[app_id] = sequence
        base = f"{app_id}-{sequence}"
        spec = args.work / f"{base}.spec.json"
        description = {
            "id": app_id, "name": result["name"], "version": result["version"],
            "sequence": sequence,
            "entries": [{"arch": arch, "image": image_path, "personality": "linux"}],
        }
        if "state_schema" in result:
            description["state_schema"] = result["state_schema"]
        spec.write_text(json.dumps(description))
        bundle = args.work / f"{base}.bundle"
        packed = args.work / f"{base}.pack.json"
        image = args.out / f"{base}.sxi"
        run(args.sxi, "build", "-spec", spec, "-payload", payload, "-root", args.root,
            "-key", args.key, "-certs", args.certs, "-o", bundle)
        run(args.sxi, "pack", "-roots", args.root.parent, "-o", image, bundle, output=packed)
        run("chmod", "-R", "u+w", bundle)
        shutil.rmtree(bundle)
        url = f"https://github.com/{REPOSITORY}/releases/download/{base}/{base}.sxi"
        options = ["-name", result["name"]]
        for field in ("summary", "description"):
            if field in result:
                options += [f"-{field}", result[field]]
        if "min_os" in result:
            options += ["-min-os", result["min_os"]]
        if "categories" in result:
            options += ["-categories", ",".join(result["categories"])]
        run(args.sxi, "index", "add", "-index", signed_index, "-arch", arch,
            "-pack", packed, "-url", url, *options)
        icon = payload / "share/icons/hicolor/scalable/apps" / f"{app_id}.svg"
        if icon.is_file():
            (args.out / "icons").mkdir(exist_ok=True)
            shutil.copyfile(icon, args.out / "icons" / icon.name)
        released.append({**result, "tag": base, "sequence": sequence,
                         "sha256": load(packed)["sha256"], "url": url})

    if not released:
        raise SystemExit("no compatible release to sign")
    run(args.sxi, "index", "sign", "-index", signed_index, "-o", args.out,
        "-key", args.key, "-certs", args.certs, "-root", args.root)
    (args.out / "releases.json").write_text(json.dumps(released, indent=2) + "\n")
    print(f"[singularity] {len(released)} releases signed")


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)

    command = commands.add_parser("matrix")
    command.add_argument("--apps", default="")
    command.set_defaults(action=matrix)

    command = commands.add_parser("select")
    command.add_argument("--apps", default="")
    for name in ("built", "refs", "work"):
        command.add_argument(f"--{name}", type=Path, required=True)
    command.set_defaults(action=select)

    command = commands.add_parser("sign")
    for name in ("work", "collection", "tags", "sxi", "root", "key", "certs", "out"):
        command.add_argument(f"--{name}", type=Path, required=True)
    command.set_defaults(action=sign)

    args = parser.parse_args()
    args.action(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
