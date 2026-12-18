import org.teavm.tooling.*;

public final class Compile {
    public static void main(String[] args) throws Exception {
        var tool = new TeaVMTool();
        tool.setTargetType(TeaVMTargetType.C);
        tool.setTargetDirectory(new java.io.File(args[0]));
        tool.setMainClass("SpiProject");
        tool.setDebugInformationGenerated(true);
        tool.setObfuscated(false);
        tool.setClassLoader(Compile.class.getClassLoader());
        tool.generate();
        for (var p : tool.getProblemProvider().getSevereProblems()) {
            var stack = new StringBuilder();
            TeaVMProblemRenderer.renderCallStack(
                    tool.getDependencyInfo().getCallGraph(), p.getLocation(), stack);
            System.out.println(stack);
            System.out.println(
                    p.getLocation().getMethod()
                            + " "
                            + p.getLocation().getSourceLocation()
                            + " "
                            + p.getText()
                            + " "
                            + java.util.Arrays.toString(p.getParams()));
        }
        if (!tool.getProblemProvider().getSevereProblems().isEmpty()) System.exit(1);
        System.out.println("Translation complete");
    }
}
