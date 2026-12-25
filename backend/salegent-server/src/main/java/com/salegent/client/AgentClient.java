package com.salegent.client;

import com.salegent.dto.CompatibilityDTO;
import com.salegent.exception.AgentUnavailableException;
import com.salegent.vo.CompatibilityVO;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

/** 调用 Python 软件核对服务，隔离外部服务异常。 */
@Component
@RequiredArgsConstructor
public class AgentClient {

    private final RestClient decisionClient;

    public CompatibilityVO check(CompatibilityDTO request) {
        try {
            CompatibilityVO result = decisionClient.post().uri("/vba")
                    .body(request).retrieve().body(CompatibilityVO.class);
            if (result == null || result.getStatus() == null || result.getStatus().isBlank()) {
                throw new AgentUnavailableException("兼容性服务返回内容不完整", null);
            }
            return result;
        } catch (RestClientException ex) {
            throw new AgentUnavailableException("兼容性服务暂不可用", ex);
        }
    }
}
