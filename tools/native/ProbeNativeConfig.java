package probe;

import com.guicedee.nativeimage.GuiceNativeConfiguration;
import com.guicedee.nativeimage.GuiceNativeRegistration;

/** Keep the same SPI classes as the WASI and JVM qualification. */
public final class ProbeNativeConfig implements GuiceNativeConfiguration {
    @Override
    public void configure(GuiceNativeRegistration registration) {
        registration.reflect(ProbeRoute.class, FeatureApp.class, ProbeRecord.class);
    }
}
