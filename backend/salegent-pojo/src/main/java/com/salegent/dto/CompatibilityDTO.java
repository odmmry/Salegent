package com.salegent.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** 发送给 Python 的软件兼容性核对请求。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class CompatibilityDTO {

    private String platform;
    private boolean lt;
}
