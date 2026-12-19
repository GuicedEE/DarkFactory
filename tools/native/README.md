# Verify SPI compileApp on GraalVM Native Image

Run from the DarkFactory root on Windows with GraalVM 25 in GRAALVM_HOME, the Visual Studio C++ build tools, Python 3, Node.js and npm. Use a test PostgreSQL database and the environment variables named by factory.example.json. The script requires every orchestrator to use MONITOR. Each invocation of the real factory entry point runs one reconciliation, including GitHub project reads and database history writes. Use a free HTTP_PORT.

Build the current JWebMP TypescriptClient and Angular packages in the existing DevSuite checkout. DEVSUITE defaults to C:\Java\DevSuite. The Angular package needs the SPI route serializer from JWebMP/Angular 47d5ecf or newer. Older snapshots can silently emit an empty route object on GraalVM.

~~~powershell
mvn -B -f C:\Java\DevSuite\JWebMP\plugins\tsclient\pom.xml -DskipTests package
mvn -B -f C:\Java\DevSuite\JWebMP\plugins\angular\pom.xml -DskipTests package
mvn -B -Pnative -DskipTests package native:compile-no-fork
python -B tools/native/build.py --local-framework
python -B tools/native/execute.py --host
~~~

The normal Maven build supplies the native plugin argument file under target/tmp. Refresh it when dependencies or the native profile change. The probe reuses the native options, metadata and GuiceNativeFeature, adds the shared SPI test providers on a separate classpath and writes target/native-probe/factory-probe.exe. With --local-framework only the two matching JWebMP plugin JARs come from DevSuite. Omit that flag to qualify the Maven-resolved artifacts. Test registrations stay outside the production application.

The executable uses za.co.gedmarc.Main, SPI discovery, GuicedEE startup, AngularTSPostStartup and normal shutdown. The fixture registers the route, application and record through IGuiceDiscovery, provides UTF-8 resources through AngularResourceProvider and retains the Java types for reflection through GuiceNativeConfiguration. Register the corresponding types in an application's own native configuration when adding new models.

The verifier creates a fresh run directory, checks the JVM and executable logs, validates the generated workspaces, regenerates in place, and tests refusal of an existing spec and an edited owned manifest. A zero process exit can still contain a logged compilation failure. With --host the verifier runs npm install, both production builds and a standalone TypeScript check for the otherwise unreferenced record. Angular and npm run on the host. The licensed Web Awesome and Font Awesome assets remain external.
