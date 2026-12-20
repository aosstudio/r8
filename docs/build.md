# Build R8

The build runs on Linux x86-64 with glibc and requires Python 3.12 or newer, GNU Make, Bash, curl, tar and flock. It downloads the pinned AOSStudio JDK 21 asset from [GitHub Releases](https://github.com/aosstudio/jdk/releases/tag/v21.0.13.1%2B2-1). The build and verification both use that JDK. The generated packages contain JVM bytecode and shell launchers and can use a compatible JDK on the target host.

```sh
git submodule update --init
make build
make verify
```

The first build fetches and verifies the inputs in [the lock file](../locks/inputs.json). `make fetch` populates the cache separately. The R8 source commits, dependencies, compiler tools and JDK archive are pinned. The input lock stays in the repository. If the locked JDK download is unavailable or its digest changes, verify the current release and update the pin.

The `build-common` submodule supplies the verified downloader and Make checks. Local builds and CI use the revision recorded by the R8 checkout.

Both builds compile the Java and Kotlin sources and generate Java bindings from upstream Protobuf schemas. The API database is copied byte for byte from the independently licensed upstream R8 Maven artifact. The R8 classes in that Maven artifact are outside the build classpath. R8 source resources, licenses and dependency notices are retained.

The standalone archive and its built JAR use the locked upstream commit timestamp and fixed archive metadata. The AGP-compatible JAR comes from the upstream Relocator running in UTC. Rebuild with the same locked inputs, Python and compression library to compare archive digests.

| Output under `out/dist/` | Use |
| --- | --- |
| `aosstudio-r8-9.5.28.tar.gz` | Standalone D8, R8 and Retrace launchers with their runtime JARs for SDK tools |
| `aosstudio-r8-9.5.29-agp.jar` | Relocated R8 library for AGP with its own Android resource shrinker dependencies and the locked R8 source revision. |

Build on `main` updates both packages in Nightly (`latest`). To publish a stable download, run [Release](../.github/workflows/release.yml) on `main` and select the upstream version and a positive build revision starting at `1`. Each run copies the matching Nightly package unchanged. For example, `v9.5.28-1` contains the standalone archive and `v9.5.29-1` contains the AGP library. Use a new revision if the bytes change.

The verification checks the packaged API database and exercises D8, R8 and Retrace in both packages. For static checks, install ShellCheck and the Python lint dependencies listed in `build-common/ci/lint-requirements.txt` and run `make check`. The pinned lint wheels target Linux x86-64 and CPython 3.14.
