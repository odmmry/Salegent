package com.salegent.service.impl;

import com.salegent.client.AgentClient;
import com.salegent.dto.CompatibilityDTO;
import com.salegent.service.CompatibilityService;
import com.salegent.service.ProductService;
import com.salegent.vo.CompatibilityVO;
import com.salegent.vo.ComputerVO;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;

import java.util.Objects;

/** 根据商城记录确定操作系统，外部调用只传平台和版本。 */
@Service
@RequiredArgsConstructor
public class CompatibilityServiceImpl implements CompatibilityService {

    private final ProductService productService;
    private final AgentClient agentClient;

    @Override
    public CompatibilityVO checkVba(String skuId, boolean lt) {
        ComputerVO computer = productService.getComputerById(skuId);
        String os = Objects.toString(computer.getOs(), "");
        String platform = os.startsWith("Windows ") ? "Windows" : os;
        return agentClient.check(new CompatibilityDTO(platform, lt));
    }
}
