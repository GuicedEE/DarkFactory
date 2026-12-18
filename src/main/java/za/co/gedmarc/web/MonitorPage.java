package za.co.gedmarc.web;

import com.jwebmp.webawesome.components.icon.WaIcon;
import com.jwebmp.webawesome.components.page.WaPage;

public class MonitorPage extends WaPage<MonitorPage> {
    public MonitorPage() {
        getHeader().add("Dark Factory Monitor");
        getNavigation().add(new WaIcon<>("house"));
        getNavigation().add("Home");
    }
}
