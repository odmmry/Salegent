package com.salegent.vo;

import com.salegent.entity.Employee;

public record EmployeeVO(long id, String username, Employee.Role role, boolean enabled) {
    public EmployeeVO(Employee e) {
        this(e.getId(), e.getUsername(), e.getRole(), e.isEnabled());
    }
}
