package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.services.AngularResourceProvider;
import com.guicedee.client.Environment;
import com.jwebmp.core.base.angular.client.services.TypescriptIndexPageConfigurator;
import com.jwebmp.core.base.html.Script;
import com.jwebmp.core.services.IPage;
import com.jwebmp.core.services.IPageConfigurator;
import com.jwebmp.webawesome.components.WebAwesomePageConfigurator;

public final class MonitorResources implements AngularResourceProvider, IPageConfigurator<MonitorResources>,
        TypescriptIndexPageConfigurator<MonitorResources> {
    private static final String ROOT = "/webawesome/";
    private static final String THEME = "wa-light wa-theme-mellow wa-palette-natural wa-brand-green";

    private static final String KIT = Environment.getSystemPropertyOrEnvironment("FACTORY_WEB_AWESOME_KIT", "").trim();

    public static void configureAssets() {
        if (!KIT.isEmpty() && !KIT.matches("[a-zA-Z0-9]+")) {
            throw new IllegalArgumentException("FACTORY_WEB_AWESOME_KIT must be a browser kit code");
        }
        WebAwesomePageConfigurator.setWaKitCode(KIT);
        System.setProperty("jwebmp.outputDirectory",
            Environment.getSystemPropertyOrEnvironment("jwebmp.outputDirectory","webroot"));
        if (!KIT.isEmpty()) return;
        WebAwesomePageConfigurator.setBasePath(ROOT);
        WebAwesomePageConfigurator.setThemePath("styles/themes/mellow.css");
        WebAwesomePageConfigurator.setPaletesPath("styles/color/palettes/natural.css");
        WebAwesomePageConfigurator.setFaFamily("sharp-duotone");
        WebAwesomePageConfigurator.setFaVariant("regular");
    }

    @Override public IPage<?> configure(IPage<?> page) {
        // The hosted loader sets the theme and the linked Font Awesome kit itself.
        if (!KIT.isEmpty()) return page;
        page.addAttribute("data-webawesome",ROOT);
        page.addAttribute("class",THEME);
        if (page.getHead().getChildren().stream().anyMatch(child ->
                child instanceof Script<?,?> script && "monitor-icons".equals(script.getID()))) return page;
        page.getHead().add(new Script<>("/monitor-icons.js","module").setID("monitor-icons"));
        return page;
    }

    @Override public java.util.Collection<String> paths() {
        return java.util.List.of("src/assets/monitor-icons.js", "src/assets/monitor.css", "src/assets/activity-skyline.svg");
    }
    @Override public java.io.InputStream open(String path) { return MonitorResources.class.getResourceAsStream("/" + path); }

    @Override public IPage<?> configureAngular(IPage<?> page) { return configure(page); }
    @Override public boolean enabled() { return true; }
}
