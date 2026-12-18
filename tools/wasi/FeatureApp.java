package probe;

import com.jwebmp.core.base.angular.client.annotations.angular.*;
import com.jwebmp.core.base.angular.client.annotations.typescript.TsDevDependency;
import za.co.gedmarc.web.MonitorBoot;
import za.co.gedmarc.web.MonitorApplication;

@TsDevDependency(value = "@angular/compiler", version = AngularToolchainVersions.ANGULAR)
@NgApp(value = "wasi-features", bootComponent = MonitorBoot.class, applicationOnly = true)
@NgTranslations(defaultLanguage = "en", supportedLanguages = {"fr"}, namespaces = {"probe"})
public final class FeatureApp extends MonitorApplication {}
