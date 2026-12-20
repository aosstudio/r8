"""Assemble the standalone CLI or the AGP-compatible R8 archive."""

from datetime import UTC, datetime
from gzip import GzipFile
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from inputs import CACHE, JDK, Lock, load_lock


DATABASE = "resources/api_database.ser"
CLI = {
    "d8": "com.android.tools.r8.D8",
    "r8": "com.android.tools.r8.R8",
    "retrace": "com.android.tools.r8.retrace.Retrace",
}
KOTLIN_SERVICE = (
    "META-INF/services/kotlin.metadata.internal.extensions.MetadataExtensions"
)


def write_jar_entry(jar: ZipFile, name: str, data: bytes, stamp: datetime) -> None:
    info = ZipInfo(
        name,
        (stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second),
    )
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    jar.writestr(info, data, compress_type=ZIP_DEFLATED)


def tar_metadata(info: tarfile.TarInfo, epoch: int) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = epoch
    info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
    return info


def source_jar(version: str, lock: Lock) -> Path:
    path = Path(f"r8-{version}.jar")
    stamp = datetime.fromtimestamp(lock["profiles"][version]["source_epoch"], UTC)
    with (
        ZipFile(path, "w") as jar,
        ZipFile(CACHE / "data" / lock["data"]["filename"]) as upstream,
    ):
        data = upstream.read(DATABASE)
        if sha256(data).hexdigest() != lock["api_database_sha256"]:
            raise ValueError("The upstream API database changed")
        write_jar_entry(jar, DATABASE, data, stamp)
        write_jar_entry(
            jar, "META-INF/aosstudio/r8/LICENSE", upstream.read("LICENSE"), stamp
        )
        for name in ("LICENSE", "LIBRARY-LICENSE"):
            write_jar_entry(
                jar,
                f"META-INF/aosstudio/r8/{name}.upstream",
                (CACHE / version / name).read_bytes(),
                stamp,
            )
        for root in (Path("classes"), Path("source/main/resources")):
            for file in sorted(root.rglob("*")):
                if file.is_file():
                    write_jar_entry(
                        jar, file.relative_to(root).as_posix(), file.read_bytes(), stamp
                    )
    return path


def standalone(version: str, source: Path, lock: Lock, dist: Path) -> None:
    package = Path(f"aosstudio-r8-{version}")
    runtime = package / "lib/r8-runtime"
    runtime.mkdir(parents=True)
    shutil.copyfile(source, package / "lib" / source.name)
    for entry in lock["runtime"]:
        shutil.copyfile(
            CACHE / "runtime" / entry["filename"], runtime / entry["filename"]
        )
    bin_dir = package / "bin"
    bin_dir.mkdir()
    for name, classname in CLI.items():
        launcher = bin_dir / name
        launcher.write_text(
            "#!/bin/sh\nset -eu\n"
            'tools_dir=$(CDPATH="" cd -- "$(dirname -- "$0")/.." && pwd)\n'
            "java=${JAVA_HOME:+$JAVA_HOME/bin/}java\n"
            f'exec "$java" -cp "$tools_dir/lib/{source.name}:$tools_dir/lib/r8-runtime/*" '
            f'"{classname}" "$@"\n'
        )
        launcher.chmod(0o755)
    for name in ("LICENSE", "LIBRARY-LICENSE"):
        shutil.copyfile(CACHE / version / name, package / name)
    epoch = lock["profiles"][version]["source_epoch"]
    with (
        (dist / lock["profiles"][version]["asset"]).open("wb") as stream,
        GzipFile(
            filename="", mode="wb", fileobj=stream, mtime=0, compresslevel=6
        ) as gzip,
        tarfile.open(fileobj=gzip, mode="w|", format=tarfile.GNU_FORMAT) as archive,
    ):
        archive.add(package, filter=lambda info: tar_metadata(info, epoch))


def relocate(version: str, source: Path, lock: Lock, dist: Path) -> None:
    deps = Path("deps.jar")
    entries: set[str] = set()
    stamp = datetime.fromtimestamp(lock["profiles"][version]["source_epoch"], UTC)
    with ZipFile(deps, "w") as jar:
        # Without release metadata R8 writes an engineering marker into DEX and maps.
        commit = lock["profiles"][version]["commit"]
        write_jar_entry(
            jar,
            "r8-version.properties",
            (
                f"version.sha={commit}\nversion.version={version}\n"
                "releaser=AOSStudio\nversion-file.version.code=1\n"
            ).encode(),
            stamp,
        )
        for entry in lock["runtime"]:
            with ZipFile(CACHE / "runtime" / entry["filename"]) as library:
                for name in sorted(library.namelist()):
                    if name in entries or name.startswith(
                        ("META-INF/versions/", "javax/annotation/", "wireless/")
                    ):
                        continue
                    if name.endswith("module-info.class"):
                        continue
                    if name.endswith(".class") or name == KOTLIN_SERVICE:
                        write_jar_entry(jar, name, library.read(name), stamp)
                        entries.add(name)

    build_rules = (CACHE / version / "build.gradle.kts").read_text()
    match = re.search(r"fun relocateDepsExceptAsm.*?\n}", build_rules, re.S)
    if match is None:
        raise ValueError("Missing upstream relocation rules")
    package = "com.android.tools.r8"
    rules = [
        f"{package}.**->{package}",
        f"{package}.keepanno.annotations.**->{package}.keepanno.annotations",
        f"{package}.keepanno.**->{package}.relocated.keepanno",
        f"org.objectweb.asm.**->{package}.org.objectweb.asm",
        *(
            rule.replace("${pkg}", package)
            for rule in re.findall(r'"([^"]+->[^"]+)"', match[0])
        ),
    ]
    classpath = os.pathsep.join(
        [
            str(source),
            *(str(CACHE / "runtime" / entry["filename"]) for entry in lock["runtime"]),
        ]
    )
    target = dist / lock["profiles"][version]["asset"]
    subprocess.run(
        [
            str(JDK / "bin/java"),
            "-Xmx6g",
            "-Djava.io.tmpdir=tmp",
            # The relocator converts its fixed epoch using the JVM's timezone.
            "-Duser.timezone=UTC",
            "-cp",
            classpath,
            "com.android.tools.r8.relocator.RelocatorCommandLine",
            "--input",
            str(source),
            "--input",
            str(deps),
            "--output",
            str(target),
            *(argument for rule in rules for argument in ("--map", rule)),
        ],
        check=True,
    )


def main() -> None:
    lock = load_lock()
    if sys.argv[1:] == ["versions"]:
        print(*lock["profiles"])
        return
    if sys.argv[1] == "verify":
        with ZipFile(sys.argv[2]) as jar:
            if sha256(jar.read(DATABASE)).hexdigest() != lock["api_database_sha256"]:
                raise ValueError("The packaged API database changed")
            jar.getinfo("META-INF/aosstudio/r8/LICENSE")
            profile = lock["profiles"][sys.argv[3]]
            if profile["asset"].endswith("-agp.jar"):
                metadata = jar.read("r8-version.properties").decode().splitlines()
                if f"version.sha={profile['commit']}" not in metadata:
                    raise ValueError("The packaged R8 source revision is incorrect")
                jar.getinfo(
                    "com/android/tools/r8/com/google/common/collect/ImmutableList.class"
                )
                jar.getinfo("com/android/tools/r8/org/objectweb/asm/ClassReader.class")
                jar.getinfo(
                    "com/android/tools/r8/com/android/resources/ResourceType.class"
                )
        return
    version, output = sys.argv[1:]
    dist = Path(output)
    source = source_jar(version, lock)
    if lock["profiles"][version]["asset"].endswith("-agp.jar"):
        relocate(version, source, lock, dist)
    else:
        standalone(version, source, lock, dist)


if __name__ == "__main__":
    main()
