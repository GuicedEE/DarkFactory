module darkfactory {
        requires com.guicedee.client;
        requires com.google.guice;
        requires com.guicedee.nativeimage;
        requires io.vertx.core;
        requires io.smallrye.mutiny;
        requires io.vertx.sql.client.codec;
        requires io.vertx.sql.client.pg;
        requires org.apache.logging.log4j;
        requires tools.jackson.databind;
        requires com.guicedee.vertx;

        requires com.guicedee.guicedinjection;
        requires com.guicedee.rest.client;
        requires com.guicedee.persistence;
        requires io.vertx.web.client;
        provides com.guicedee.client.services.IGuiceDiscovery with za.co.gedmarc.FactoryModule;
        provides com.guicedee.client.services.lifecycle.IGuiceModule with za.co.gedmarc.FactoryModule;
        provides com.guicedee.client.services.lifecycle.IGuicePostStartup with za.co.gedmarc.Application;
        provides com.guicedee.client.services.lifecycle.IGuicePreDestroy with za.co.gedmarc.Application;
        requires io.vertx.sql.client;
        opens za.co.gedmarc to com.guicedee.vertx, com.guicedee.guicedinjection, tools.jackson.databind, com.google.guice, com.guicedee.rest.client;
        provides com.guicedee.nativeimage.GuiceNativeConfiguration with za.co.gedmarc.NativeConfig;
}
