package com.salegent.dto;

import lombok.Data;

/** 目标销售状态与管理员上一次看到的上下架版本。 */
@Data
public class ListingDTO {
    private Integer status;
    private Integer version;
}
