# Dark Factory SPI project generation on WASI

This local Windows qualification uses the Java 25 monitor, its application discovery provider, its Web Awesome resources and a test-only Angular route. The guest calls the production TypeScriptCompiler.compileApp() and writes the workspace under a fresh Wasmtime preopen. No host Java process generates files in that directory.

## Inputs

Use the prepared GuicedEE WASI experiment with its c-angular-render dependencies, revision 5 TeaVM compiler, Jackson profile, compatibility classes, WASI SDK 34 and Wasmtime 50. Set WASI_EXPERIMENT to that workspace and DEVSUITE to the development suite if they are outside C:\Java. Compile GuicedEE Client, JWebMP Core, TypescriptClient (tsclient) and Angular in their existing workspaces. The probe reads their Maven target/classes ahead of the dependencies from the factory runtime.

Run from the Dark Factory root.

~~~powershell
mvn -B test-compile dependency:build-classpath "-Dmdep.outputFile=target/web-path.txt" "-DincludeScope=runtime"
python tools/wasi/build.py
python tools/wasi/execute.py --run-only --host
~~~

The second command builds the Wasm binary and runs the guest. The third repeats the guest run in a fresh folder and runs both Angular production builds on the host. It also type-checks the standalone record with the generated workspace’s TypeScript compiler and verifies that Angular copied the dictionaries into the browser distribution. For a JVM comparison, put target/wasi/probe-classes on the classpath alongside the normal Java module path and launch the monitor with JWEBMP_PROCESS_ANGULAR_TS=true, --add-exports darkfactory/za.co.gedmarc.web=ALL-UNNAMED and -Djwebmp.outputDirectory=target/jvm-features. Use the same framework classes as the guest. Set WASI_REFERENCE to override the reference directory. The verifier compares the generated file inventory and reports byte differences if this reference exists.

## Scope

The standalone WASI profile uses explicit constructor bindings, a console logger, Java stream file operations, embedded Angular templates, the application's real SPI registrations and the experiment's compiler and runtime fixes. It does not start Vert.x, PostgreSQL, GitHub access or a GuicedEE server inside the guest. The asset under test is the monitor's icon library registration script. Licensed SVG and Web Awesome distribution directories stay on the host.

The guest generates the default monitor and a separate applicationOnly fixture. Both discover the registered route and record through IGuiceDiscovery. The second app selects the probe namespace from an AngularResourceProvider. The test verifies nested English and French dictionaries, UTF-8, the manifest, translation initialization, the Architect build and exact ownership of all four configuration files. It regenerates in place and checks refusal of both a nested test file and an edited, previously generated package.json in separate guest directories.

TeaVM's RecordComponent adapter uses the retained instance fields and accessors of the registered record. ProjectReflection retains the model's constructor, fields and methods. The verifier checks declaration order, primitive types, an optional string, a generic list and an ignored property. This profile covers the renderer’s reflection surface. It does not provide general JVM classpath scanning. Unsupported operations throw if reached. A failure during best-effort generation must fail verification even when the guest exits successfully.
