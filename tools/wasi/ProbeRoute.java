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

    public static final class Registration implements IGuiceDiscovery<Registration> {
        public java.util.List<Class<?>> classes() {
            return java.util.List.of(ProbeRoute.class);
        }
    }
}
