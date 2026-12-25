package com.salegent.service;

import com.salegent.vo.ComputerVO;
import com.salegent.vo.StorefrontVO;

import java.util.List;

/** 用户端商品查询服务。 */
public interface ProductService {

    /** 查询商城品类、参数模板和商品列表。 */
    StorefrontVO getStorefront();

    /** 商家编辑时需要看到所有已下架配置。 */
    StorefrontVO getAdminCatalog();

    /** 查询电脑配置列表，按 SKU 排序。 */
    List<ComputerVO> listComputers();

    /**
     * 根据 SKU 查询电脑配置。
     * @param skuId 商城配置编号
     * @return 已核实品类的电脑配置
     */
    ComputerVO getComputerById(String skuId);
}
