package probe;

import com.guicedee.client.services.IGuiceDiscovery;
import com.jwebmp.core.base.angular.client.annotations.angular.NgComponent;
import com.jwebmp.core.base.angular.client.annotations.routing.NgRoutable;
import com.jwebmp.core.base.angular.client.services.interfaces.INgComponent;
import com.jwebmp.core.base.html.DivSimple;

@NgComponent("probe-route")
@NgRoutable(path = "probe")
public final class ProbeRoute extends DivSimple<ProbeRoute> implements INgComponent<ProbeRoute> {
    public ProbeRoute() {
        add("WASI project route");
    }

    public static final class Registration implements IGuiceDiscovery<Registration>,
            com.jwebmp.core.base.angular.services.AngularResourceProvider {
        private static final String ROOT = "META-INF/jwebmp/i18n/probe/";

        public java.util.List<String> paths() {
            return java.util.List.of(ROOT + "en.json", ROOT + "fr.json");
        }

        public java.io.InputStream open(String path) throws java.io.IOException {
            String label = switch (path) {
                case ROOT + "en.json" -> "Ready";
                case ROOT + "fr.json" -> "Pr\u00eat";
                default -> throw new java.io.FileNotFoundException(path);
            };
            String json = "{\"status\":{\"label\":\"" + label + "\"}}";
            return new java.io.ByteArrayInputStream(json.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }

        public java.util.List<Class<?>> classes() {
            return java.util.List.of(ProbeRoute.class, FeatureApp.class, ProbeRecord.class);
        }
    }
}
