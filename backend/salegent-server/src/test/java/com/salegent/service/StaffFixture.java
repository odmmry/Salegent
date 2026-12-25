package com.salegent.service;

import com.salegent.mapper.EmployeeMapper;

/** 集成测试使用本地管理员当前版本，不依赖初始密码文件。 */
public final class StaffFixture {
    public static String token(EmployeeService service, EmployeeMapper mapper) {
        return service.issue(mapper.login("admin"), false).token();
    }
}
