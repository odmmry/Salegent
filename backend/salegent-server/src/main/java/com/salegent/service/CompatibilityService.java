package com.salegent.service;

import com.salegent.vo.CompatibilityVO;

/** 软件兼容性核对服务。 */
public interface CompatibilityService {

    /**
     * 核对当前电脑能否运行指定版本的 VBA 宏。
     * @param skuId 电脑配置编号
     * @param lt 是否使用 LT 版
     */
    CompatibilityVO checkVba(String skuId, boolean lt);
}
