package org.teavm.classlib.java.lang.reflect;

import java.lang.annotation.Annotation;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Type;

/** TeaVM classlib surface used by the JWebMP record renderer. */
public final class TRecordComponent {
    private final Field field;

    public static TRecordComponent[] of(Class<?> type) {
        if (!type.isRecord()) return null;
        var fields = type.getDeclaredFields();
        var components = new java.util.ArrayList<TRecordComponent>();
        for (Field field : fields) {
            if (!java.lang.reflect.Modifier.isStatic(field.getModifiers()))
                components.add(new TRecordComponent(field));
        }
        return components.toArray(new TRecordComponent[0]);
    }

    private TRecordComponent(Field field) {
        this.field = field;
    }

    public String getName() { return field.getName(); }
    public Class<?> getType() { return field.getType(); }
    public Type getGenericType() { return field.getGenericType(); }
    public boolean isAnnotationPresent(Class<? extends Annotation> type) {
        return field.isAnnotationPresent(type);
    }

    public Method getAccessor() {
        try {
            return field.getDeclaringClass().getDeclaredMethod(getName());
        } catch (NoSuchMethodException ex) {
            throw new IllegalStateException("Missing record accessor " + getName(), ex);
        }
    }
}
