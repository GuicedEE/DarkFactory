import org.teavm.extension.introspect.IntrospectClass;
import org.teavm.extension.introspect.IntrospectMember;
import org.teavm.extension.spi.reflection.ReflectionPolicy;

import java.util.ArrayList;
import java.util.Collection;

/** Keep the field and generic signature inspected by the TypeScript data type renderer. */
public final class ProjectReflection implements ReflectionPolicy {
    @Override
    public Collection<IntrospectMember> classAccessibleMembers(IntrospectClass<?> type) {
        var members = new ArrayList<IntrospectMember>();
        if (type != null && type.name().equals("com.jwebmp.core.base.angular.client.DynamicData"))
            members.addAll(type.declaredFields());
        if (type != null && type.name().equals("probe.ProbeRecord")) {
            members.addAll(type.declaredFields());
            members.addAll(type.declaredMethods());
        }
        return members;
    }

    @Override
    public boolean isClassFoundByName(IntrospectClass<?> type) {
        return false;
    }
}
