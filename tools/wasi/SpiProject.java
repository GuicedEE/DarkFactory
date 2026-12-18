import com.guicedee.client.utils.Discovery;
import com.jwebmp.core.base.angular.services.compiler.TypeScriptCompiler;

import za.co.gedmarc.web.MonitorApplication;

public final class SpiProject {
    public static void main(String[] args) throws Exception {
        System.setProperty("GUICEDEE_DISCOVERY_MODE", "spi");
        System.setProperty("jwebmp.outputDirectory", "/project");
        za.co.gedmarc.web.MonitorResources.configureAssets();
        System.out.println("Starting SPI discovery");
        if (Discovery.scanResult() != null
                || !TypeScriptCompiler.getAllAppsClasses().contains(probe.FeatureApp.class)
                || !TypeScriptCompiler.getAllAppsClasses().contains(MonitorApplication.class))
            throw new AssertionError("SPI discovery failed");
        System.out.println("Discovered MonitorApplication");
        new TypeScriptCompiler(new MonitorApplication()).compileApp();
        new TypeScriptCompiler(new probe.FeatureApp()).compileApp();
        System.out.println("SPI_COMPILE_APP_COMPLETE");
    }
}
