# Dark Factory SPI project generation on WASI

This local Windows qualification uses the Java 25 monitor, its application discovery provider, its Web Awesome resources and a test-only Angular route. The guest calls the production TypeScriptCompiler.compileApp() and writes the workspace under a fresh Wasmtime preopen. No host Java process generates files in that directory.

## Inputs

Use the prepared GuicedEE WASI experiment with its c-angular-render dependencies, revision 5 TeaVM compiler, Jackson profile, compatibility classes, WASI SDK 34 and Wasmtime 50. Set WASI_EXPERIMENT to that workspace and DEVSUITE to the development suite if they are outside C:\Java. Compile GuicedEE Client, JWebMP Core and Angular in their existing workspaces. The probe reads their Maven target/classes ahead of the dependencies from the factory runtime.

Run from the Dark Factory root.

~~~powershell
mvn -B test-compile dependency:build-classpath "-Dmdep.outputFile=target/web-path.txt" "-DincludeScope=runtime"
python tools/wasi/build.py
python tools/wasi/execute.py --run-only --host
~~~

The second command builds the Wasm binary and runs the guest. The third repeats the guest run in a fresh folder and runs the host Angular production build. For a JVM comparison, put target/wasi/probe-classes on the classpath alongside the normal Java module path and launch the monitor with JWEBMP_PROCESS_ANGULAR_TS=true and -Djwebmp.outputDirectory=target/jvm-project. The verifier compares the generated file inventory and reports byte differences if this reference exists.

## Scope

The standalone WASI profile uses explicit constructor bindings, a console logger, Java stream file operations, embedded Angular templates, the application's real SPI registrations and the experiment's compiler and runtime fixes. It does not start Vert.x, PostgreSQL, GitHub access or a GuicedEE server inside the guest. The asset under test is the monitor's icon library registration script. Licensed SVG and Web Awesome distribution directories stay on the host.

This test targets the default monitor scaffold. Optional NIO ownership checks for applicationOnly, translation export, record data model reflection and JVM classpath scanning are outside the profile. Unsupported operations throw if reached. A failure during best-effort generation must fail verification even when the guest exits successfully.
