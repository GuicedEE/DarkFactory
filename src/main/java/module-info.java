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
        requires com.jwebmp.core;
        requires com.jwebmp.core.angular;
        requires com.jwebmp.core.base.angular.client;
        requires com.jwebmp.webawesome;
        requires transitive com.jwebmp.webawesomepro;

        requires com.guicedee.guicedinjection;
        requires com.guicedee.rest.client;
        requires com.guicedee.rest;
        requires jakarta.annotation;
        requires io.vertx.auth.common;
        requires com.guicedee.persistence;
        requires io.vertx.web.client;
        requires com.guicedee.vertx.web;
        requires io.vertx.web;
        provides com.guicedee.vertx.web.spi.VertxRouterConfigurator with za.co.gedmarc.web.MonitorRouter;
        provides com.guicedee.client.services.IGuiceDiscovery with za.co.gedmarc.FactoryModule;
        provides com.guicedee.client.services.lifecycle.IGuiceModule with za.co.gedmarc.FactoryModule;
        provides com.guicedee.client.services.lifecycle.IGuicePostStartup with za.co.gedmarc.Application;
        provides com.guicedee.client.services.lifecycle.IGuicePreDestroy with za.co.gedmarc.Application;
        requires io.vertx.sql.client;
        opens za.co.gedmarc to com.guicedee.vertx, com.guicedee.guicedinjection, tools.jackson.databind, com.google.guice, com.guicedee.rest.client;
        opens za.co.gedmarc.config to tools.jackson.databind;
        opens za.co.gedmarc.client to com.google.guice, com.guicedee.rest.client, com.guicedee.guicedinjection;
        opens za.co.gedmarc.delivery to com.google.guice;
        opens za.co.gedmarc.history to com.google.guice;
        opens za.co.gedmarc.orchestration to com.google.guice, com.guicedee.vertx, com.guicedee.guicedinjection;
        opens za.co.gedmarc.web to com.guicedee.rest, com.google.guice, com.guicedee.vertx, com.guicedee.guicedinjection,
            com.jwebmp.core, com.jwebmp.core.angular, com.jwebmp.core.base.angular.client, tools.jackson.databind;
        provides com.jwebmp.core.base.angular.services.AngularResourceProvider with za.co.gedmarc.web.MonitorResources;
        provides com.jwebmp.core.services.IPageConfigurator with za.co.gedmarc.web.MonitorResources;
        provides com.jwebmp.core.base.angular.client.services.TypescriptIndexPageConfigurator with za.co.gedmarc.web.MonitorResources;
        provides com.guicedee.nativeimage.GuiceNativeConfiguration with za.co.gedmarc.NativeConfig;
}
