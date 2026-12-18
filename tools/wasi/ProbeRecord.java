package probe;

import com.fasterxml.jackson.annotation.JsonIgnore;
import com.jwebmp.core.base.angular.client.annotations.angular.NgDataType;
import com.jwebmp.core.base.angular.client.services.interfaces.INgDataType;
import java.util.List;

@NgDataType
public record ProbeRecord(String label, int count, boolean enabled, List<String> tags, @JsonIgnore String hidden)
        implements INgDataType<ProbeRecord> {}
