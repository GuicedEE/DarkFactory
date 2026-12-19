package za.co.gedmarc.web;

import com.guicedee.client.Environment;
import com.jwebmp.core.base.angular.client.annotations.angular.NgApp;
import com.jwebmp.core.base.angular.services.NGApplication;
import com.jwebmp.core.base.angular.client.annotations.typescript.TsDevDependency;
import com.jwebmp.core.base.servlets.enumarations.DevelopmentEnvironments;
import com.jwebmp.core.enumerations.CacheControl;

@TsDevDependency(value = "@angular/compiler", version = "^22.0.0")
@com.jwebmp.core.base.angular.client.annotations.angularconfig.NgStyleSheet("public/monitor.css")
@NgApp(value = "darkfactory", bootComponent = MonitorBoot.class)
public class MonitorApplication extends NGApplication<MonitorApplication> {
    @Override
    public void init() {
        getOptions().setTitle("Dark Factory Monitor").setAuthor("GedMarc")
            .setDescription("Dark Factory Monitor").setCacheControl(CacheControl.NO_CACHE);
        setRunningEnvironment("PRODUCTION".equalsIgnoreCase(Environment.getSystemPropertyOrEnvironment(
            "WEB_ENVIRONMENT","DEVELOPMENT")) ? DevelopmentEnvironments.Production : DevelopmentEnvironments.Development);
        super.init();
    }
}
