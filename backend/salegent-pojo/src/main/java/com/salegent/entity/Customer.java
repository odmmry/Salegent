package com.salegent.entity;

import lombok.Getter;
import lombok.Setter;

/** 仅供账号服务读写，避免将密码摘要传给页面或写进日志。 */
@Getter
@Setter
public class Customer {
    private Long id;
    private String username;
    private String passwordHash;
}
