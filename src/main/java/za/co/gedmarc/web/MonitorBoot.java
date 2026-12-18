package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.client.annotations.angular.NgComponent;
import com.jwebmp.core.base.angular.client.services.interfaces.INgComponent;
import com.jwebmp.core.base.html.DivSimple;

@NgComponent("dark-factory-monitor")
public final class MonitorBoot extends DivSimple<MonitorBoot> implements INgComponent<MonitorBoot> {
    public MonitorBoot() {
        add(new MonitorPage());
        setTag("ng-container");
    }
}
