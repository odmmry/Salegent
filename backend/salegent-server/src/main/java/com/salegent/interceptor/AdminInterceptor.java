package com.salegent.interceptor;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.controller.admin.EmployeeController;
import com.salegent.entity.Employee;
import com.salegent.result.Result;
import com.salegent.service.EmployeeService;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import org.springframework.web.method.HandlerMethod;
import org.springframework.web.servlet.HandlerInterceptor;
import java.io.IOException;
import java.util.Arrays;

@Component
@Profile("mysql")
@RequiredArgsConstructor
public class AdminInterceptor implements HandlerInterceptor {
    private final EmployeeService employees;
    private final ObjectMapper json;

    /** 按实际处理方法授权。新增管理接口未声明权限时默认拒绝。 */
    @Override
    public boolean preHandle(HttpServletRequest req, HttpServletResponse res, Object handler) throws IOException {
        if (!(handler instanceof HandlerMethod method)
                || !method.getBeanType().getPackageName().startsWith("com.salegent.controller.admin")) return true;
        res.setHeader("Cache-Control", "no-store");
        if (method.getBeanType() == EmployeeController.class && method.getMethod().getName().equals("login")) return true;
        String auth = req.getHeader("Authorization");
        boolean restore = method.getBeanType() == EmployeeController.class && method.getMethod().getName().equals("session");
        if (auth == null || restore) {
            var cookie = org.springframework.web.util.WebUtils.getCookie(req, EmployeeController.COOKIE);
            if (cookie == null) return deny(res, 401, "请登录员工账号");
            String expected = restore ? "restore" : EmployeeController.fingerprint(cookie.getValue());
            if (!expected.equals(req.getHeader("X-Staff-Session"))) return deny(res, 401, "登录已变化，请刷新页面");
            auth = "Bearer " + cookie.getValue();
        }
        Employee employee = employees.current(auth);
        if (employee == null) return deny(res, 401, "请重新登录员工账号");
        StaffOnly rule = method.getMethodAnnotation(StaffOnly.class);
        if (rule == null) rule = method.getBeanType().getAnnotation(StaffOnly.class);
        if (rule == null || (employee.getRole() != Employee.Role.ADMIN &&
                !Arrays.asList(rule.value()).contains(employee.getRole()))) return deny(res, 403, "当前岗位无权执行该操作");
        req.setAttribute("employee", employee);
        return true;
    }

    private boolean deny(HttpServletResponse res, int status, String message) throws IOException {
        res.setStatus(status);
        res.setContentType("application/json;charset=UTF-8");
        json.writeValue(res.getOutputStream(), Result.error(message));
        return false;
    }
}
