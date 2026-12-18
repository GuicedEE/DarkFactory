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
        requires io.vertx.sql.client;
        opens za.co.gedmarc to tools.jackson.databind, com.google.guice, com.guicedee.rest.client;
        provides com.guicedee.nativeimage.GuiceNativeConfiguration with za.co.gedmarc.NativeConfig;
}
