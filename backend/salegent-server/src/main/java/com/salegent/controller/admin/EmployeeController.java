package com.salegent.controller.admin;

import com.salegent.entity.Employee;
import com.salegent.entity.Employee.Role;
import com.salegent.interceptor.StaffOnly;
import com.salegent.result.Result;
import com.salegent.service.EmployeeService;
import com.salegent.vo.EmployeeVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseCookie;
import jakarta.servlet.http.HttpServletResponse;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.nio.charset.StandardCharsets;
import java.util.HexFormat;
import static com.salegent.entity.Employee.Role.*;

@RestController
@RequestMapping("/api/admin/employees")
@Profile("mysql")
@RequiredArgsConstructor
public class EmployeeController {
    private final EmployeeService service;
    public static final String COOKIE = "SALEGENT_STAFF";
    @Value("${salegent.jwt.secure}") private boolean secure;
    public record Credentials(String username, String password, boolean remember) {}
    public record Password(String current, String next) {}

    private void cookie(HttpServletResponse res, String value, int seconds) {
        res.addHeader("Set-Cookie", ResponseCookie.from(COOKIE, value).path("/api/admin")
                .httpOnly(true).sameSite("Strict").secure(secure).maxAge(seconds).build().toString());
    }

    /** 页面仅持有会话校验值，跨标签切换账号后旧页面的操作不能冒用新身份。 */
    public static String fingerprint(String token) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(token.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
    public record NewEmployee(String username, String password, Role role) {}
    public record Assignment(Role role, Boolean enabled) {}

    @PostMapping(value="/login", consumes="application/json")
    public Result<EmployeeService.Session> login(@RequestBody Credentials dto, HttpServletResponse response,
            @RequestHeader(value="X-Staff-Client", required=false) String client) {
        boolean browser = "web".equals(client);
        var session = service.login(dto.username(), dto.password(), browser && dto.remember());
        if (!browser) return Result.success(session);
        cookie(response, session.token(), dto.remember() ? 28800 : 1800);
        return Result.success(new EmployeeService.Session(session.employee(), fingerprint(session.token())));
    }

    @StaffOnly({OPERATOR, SUPPORT, WAREHOUSE})
    @GetMapping("/session")
    public Result<EmployeeService.Session> session(@RequestAttribute("employee") Employee employee,
            @CookieValue(COOKIE) String token) {
        return Result.success(new EmployeeService.Session(new EmployeeVO(employee), fingerprint(token)));
    }

    @StaffOnly({OPERATOR, SUPPORT, WAREHOUSE})
    @PutMapping("/password")
    public Result<Boolean> password(@RequestAttribute("employee") Employee employee, @RequestBody Password dto,
                                    HttpServletResponse response) {
        service.password(employee, dto.current(), dto.next());
        cookie(response, "", 0);
        return Result.success(true);
    }

    @StaffOnly({OPERATOR, SUPPORT, WAREHOUSE})
    @PostMapping("/logout")
    public Result<Boolean> logout(@RequestAttribute("employee") Employee employee, HttpServletResponse response) {
        service.logout(employee);
        cookie(response, "", 0);
        return Result.success(true);
    }

    /** 知识服务只获取当前员工的公开资料，沿用拦截器的会话校验和岗位限制。 */
    @StaffOnly(OPERATOR)
    @GetMapping("/knowledge-access")
    public Result<EmployeeVO> knowledgeAccess(@RequestAttribute("employee") Employee employee) {
        return Result.success(new EmployeeVO(employee));
    }

    @StaffOnly(ADMIN)
    @GetMapping
    public Result<List<EmployeeVO>> list() {
        return Result.success(service.list());
    }

    @StaffOnly(ADMIN)
    @PostMapping
    public Result<Boolean> create(@RequestBody NewEmployee dto) {
        service.create(dto.username(), dto.password(), dto.role());
        return Result.success(true);
    }

    @StaffOnly(ADMIN)
    @PutMapping("/{id}")
    public Result<Boolean> change(@PathVariable long id, @RequestBody Assignment dto) {
        service.change(id, dto.role(), dto.enabled());
        return Result.success(true);
    }
}
