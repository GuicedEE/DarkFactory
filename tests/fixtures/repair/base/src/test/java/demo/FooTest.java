package demo;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class FooTest {
    @Test
    void addsNumbers() {
        assertEquals(5, Foo.add(2, 3));
    }

    @Test
    void addsZero() {
        assertEquals(7, Foo.add(7, 0));
    }
}
