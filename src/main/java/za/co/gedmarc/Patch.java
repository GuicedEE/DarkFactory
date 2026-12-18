package za.co.gedmarc;

import io.vertx.core.json.JsonObject;

/** Whole-file hunks preserve the original text as a precondition for git apply. */
final class Patch {
    static String create(JsonObject originals, JsonObject replacements) {
        if (replacements == null || replacements.isEmpty()) throw new IllegalArgumentException("Empty candidate");
        var result = new StringBuilder();
        for (var entry : replacements) {
            String path = entry.getKey();
            String before = originals.getString(path);
            if (before == null || !(entry.getValue() instanceof String after) || after.isBlank() ||
                after.equals(before) || after.indexOf(0)>=0)
                throw new IllegalArgumentException("Invalid candidate");
            result.append("diff --git a/").append(path).append(" b/").append(path)
                .append("\n--- a/").append(path).append("\n+++ b/").append(path)
                .append("\n@@ -").append(range(before)).append(" +").append(range(after)).append(" @@\n");
            append(result,'-',before);
            append(result,'+',after);
        }
        return result.toString();
    }

    private static String range(String text) {
        if (text.isEmpty()) return "0,0";
        return "1," + (text.chars().filter(c -> c=='\n').count() + (text.endsWith("\n") ? 0 : 1));
    }

    private static void append(StringBuilder result, char sign, String text) {
        int start = 0;
        while (start < text.length()) {
            int end = text.indexOf('\n',start);
            result.append(sign);
            if (end < 0) {
                result.append(text,start,text.length()).append("\n\\ No newline at end of file\n");
                return;
            }
            result.append(text,start,end+1);
            start = end+1;
        }
    }
}
