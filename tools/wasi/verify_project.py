"""Check the SPI compiler output from both closed-world runtimes."""
import json
from pathlib import Path
import re
import subprocess


def compare(app, reference_root):
    reference = reference_root / "webroot" / app.name
    if reference.is_dir():
        expected = {f.relative_to(reference) for sub in ("src", "public") for f in (reference/sub).rglob("*") if f.is_file()}
        expected.update(Path(f) for f in [".npmrc", "angular.json", "package.json", "tsconfig.json", "tsconfig.app.json", "tsconfig.spec.json" if app.name == "darkfactory" else ".jwebmp-application-toolchain.json"])
        actual = {f.relative_to(app) for f in app.rglob("*") if f.is_file()}
        if expected != actual:
            raise RuntimeError(f"File set differs: {expected ^ actual}")
        changed = [f.as_posix() for f in sorted(expected) if (reference/f).read_bytes() != (app/f).read_bytes()]
        print(f"{app.name}: {len(expected)} files, byte differences: {changed}")
        for relative in changed:
            jvm = (reference/relative).read_text(encoding="utf8")
            guest = (app/relative).read_text(encoding="utf8")
            if relative == ".jwebmp-application-toolchain.json":
                # The JVM and WASI pretty printers use different line endings.
                # Compare the underlying manifests separately and check exact ownership in verify_features.
                if json.loads(jvm).keys() != json.loads(guest).keys():
                    raise RuntimeError("Ownership differs")
            elif relative in ("angular.json", "package.json"):
                if json.loads(jvm) != json.loads(guest):
                    raise RuntimeError("Configuration differs: " + relative)
            elif relative.endswith("TranslationService.ts"):
                # Reflection may enumerate methods in a different order. Compare whole bodies.
                def methods(source):
                    header, body = source.split("\n\t}\n", 1)
                    return header, sorted(part.strip() for part in body.split("\n}\n"))
                if methods(jvm) != methods(guest):
                    raise RuntimeError("Translation service differs")
            elif relative.endswith(("DynamicData.ts", "AngularRoutingModule.ts", "ProbeRecord.ts", ".json")):
                if jvm.strip() != guest.strip():
                    raise RuntimeError("Generated contract differs: " + relative)
            elif relative == "src/index.html":
                if sorted(jvm.splitlines()) != sorted(guest.splitlines()):
                    raise RuntimeError("Index contents differ")


def verify_features(app):
    def read(name):
        return (app / name).read_bytes().decode("utf8")

    bundles = "public/i18n/jwebmp/"
    for lang, label in (("en", "Ready"), ("fr", "Pr\u00eat")):
        if json.loads(read(bundles + lang + ".json")) != {"probe.status.label": label}:
            raise RuntimeError("Wrong dictionary for " + lang)
    if json.loads(read(bundles + "manifest.json")) != {
            "defaultLanguage": "en", "languages": ["en", "fr"], "namespaces": ["probe"]}:
        raise RuntimeError("Translation manifest mismatch")
    config = read("src/app/app.config.ts")
    if ("jwebmpInject(TranslationService).initialize()" not in config
            or "i18n/jwebmp/{language}.json" not in config
            or not next(app.rglob("TranslationService.ts")).stat().st_size):
        raise RuntimeError("Missing translation initialization")
    manifest = json.loads(read("package.json"))
    workspace = json.loads(read("angular.json"))
    dev = manifest["devDependencies"]
    if ("test" in workspace["projects"]["JWebMP"]["architect"] or "$schema" in workspace
            or (app / "tsconfig.spec.json").exists() or "@angular/cli" in dev
            or "@angular-devkit/architect" not in dev or "@jsverse/transloco" not in manifest["dependencies"]
            or manifest["scripts"]["build-prod"] != "architect JWebMP:build:production"):
        raise RuntimeError("Invalid applicationOnly toolchain")
    owned = json.loads(read(".jwebmp-application-toolchain.json"))
    if owned != {name: read(name) for name in ("package.json", "angular.json", "tsconfig.json", "tsconfig.app.json")}:
        raise RuntimeError("Incomplete ownership record")
    model = read("src/app/probe/ProbeRecord/ProbeRecord.ts")
    if "".join(model.split()) != "exportinterfaceProbeRecord{label?:string;count:number;enabled:boolean;tags?:string[];}":
        raise RuntimeError("Unexpected record model: " + model)


def verify(project, reference_root):
    app = project/"webroot/darkfactory"
    for name in ["package.json","angular.json","src/index.html","src/main.ts","src/app/app.config.ts",
                 "src/app/za/co/gedmarc/web/MonitorBoot/MonitorBoot.ts",
                 "src/app/com/jwebmp/core/base/angular/modules/services/angular/AngularRoutingModule/AngularRoutingModule.ts",
                 "public/monitor-icons.js"]:
        if not (app/name).stat().st_size:
            raise RuntimeError("Empty output "+name)
    routes = next(app.rglob("AngularRoutingModule.ts")).read_text(encoding="utf8")
    if "ProbeRoute" not in routes or '"probe"' not in routes:
        raise RuntimeError("Missing registered route")
    if "WASI project route" not in (app/"src/app/probe/ProbeRoute/ProbeRoute.html").read_text(encoding="utf8"):
        raise RuntimeError("Missing route template")
    dynamic = next(app.rglob("DynamicData.ts")).read_text(encoding="utf8")
    if not re.search(r"\bout\?\s*:\s*any\[\]", dynamic):
        raise RuntimeError("Missing reflected data field")


    feature = project / "webroot/wasi-features"
    verify_features(feature)
    compare(app, reference_root)
    compare(feature, reference_root)
    if not (app / "tsconfig.spec.json").is_file() or (app / "public/i18n/jwebmp/manifest.json").exists():
        raise RuntimeError("Feature configuration leaked into the default monitor")
    if (app/"public/monitor-icons.js").read_bytes()!=Path("src/main/resources/src/assets/monitor-icons.js").read_bytes():
        raise RuntimeError("Asset mismatch")
    return feature


def build_browser(project):
    project = project.resolve()
    app = project / "webroot/darkfactory"
    feature = project / "webroot/wasi-features"
    import shutil
    npm = shutil.which("npm.cmd")
    if not npm:
        raise RuntimeError("npm.cmd is required for --host")
    for workspace in (app, feature):
        for args in (["install", "--legacy-peer-deps", "--no-audit", "--no-fund"], ["run", "build-prod"]):
            subprocess.run([npm, *args], cwd=workspace, check=True, timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
        if not (workspace / "dist/jwebmp/browser/index.html").is_file():
            raise RuntimeError("No Angular browser build")
    for name in ("manifest.json", "en.json", "fr.json"):
        path = Path("i18n/jwebmp") / name
        if (feature / "public" / path).read_bytes() != (feature / "dist/jwebmp/browser" / path).read_bytes():
            raise RuntimeError("Missing production translation " + name)
    subprocess.run([feature / "node_modules/.bin/tsc.cmd", "--noEmit", "--skipLibCheck", "--ignoreConfig",
                    "src/app/probe/ProbeRecord/ProbeRecord.ts"], cwd=feature, check=True, timeout=60,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    print("Both production builds, translations and standalone model verified", flush=True)
