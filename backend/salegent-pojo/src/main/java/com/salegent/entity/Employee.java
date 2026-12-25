package com.salegent.entity;

import lombok.Data;

@Data
public class Employee {
    public enum Role { ADMIN, OPERATOR, SUPPORT, WAREHOUSE }
    private long id, tokenVersion;
    private String username, passwordHash;
    private Role role;
    private boolean enabled;
}
