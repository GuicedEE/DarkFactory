package za.co.gedmarc;

import za.co.gedmarc.config.Config;
import za.co.gedmarc.web.MonitorResources;

import com.guicedee.client.IGuiceContext;
import com.guicedee.guicedinjection.GuiceApplication;
import java.io.*;
import java.nio.file.*;

public final class Main {
    static record Launch(Config config, boolean once) {}
    static Launch launch;

    public static void main(String[] args) {
        if (args.length > 1 && !(args.length == 2 && args[1].equals("--once")))
            throw new IllegalArgumentException("Expected [config.json [--once]]");
        System.setProperty("GUICEDEE_DISCOVERY_MODE","spi");
        MonitorResources.configureAssets();
        GuiceApplication.run(() -> {
            if (Main.class.getModule().isNamed()) IGuiceContext.registerModule(Main.class);
            else IGuiceContext.registerModule("darkfactory");
            Path file = Path.of(args.length == 0 ? "factory.json" : args[0]);
            try {
                launch = new Launch(Config.parse(Files.readString(file)),args.length==2);
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        });
        IGuiceContext.get(Application.class).run();
    }
}
