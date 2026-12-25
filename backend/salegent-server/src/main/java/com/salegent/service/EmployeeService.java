package com.salegent.service;

import com.salegent.entity.Employee;
import com.salegent.entity.Employee.Role;
import com.salegent.mapper.EmployeeMapper;
import com.salegent.vo.EmployeeVO;
import io.jsonwebtoken.*;
import io.jsonwebtoken.security.Keys;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.security.crypto.password.Pbkdf2PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;
import javax.crypto.SecretKey;
import java.time.Instant;
import java.util.*;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
public class EmployeeService {
    public record Session(EmployeeVO employee, String token) {}
    private static final String ISSUER = "salegent-workbench", AUDIENCE = "salegent-employee";
    private final EmployeeMapper mapper;
    private final SecretKey key;
    private final JwtParser parser;
    private final Pbkdf2PasswordEncoder encoder = Pbkdf2PasswordEncoder.defaultsForSpringSecurity_v5_8();
    private final String dummy = encoder.encode("unused");

    public EmployeeService(EmployeeMapper mapper, @Value("${salegent.jwt.key}") String secret) {
        this.mapper = mapper;
        key = Keys.hmacShaKeyFor(Base64.getDecoder().decode(secret));
        parser = Jwts.parser().verifyWith(key).requireIssuer(ISSUER).requireAudience(AUDIENCE)
                .sig().clear().add(Jwts.SIG.HS256).and().build();
    }

    public Session login(String username, String password, boolean remember) {
        Employee e = mapper.login(username);
        if (password == null || password.length() > 128 ||
                !encoder.matches(password, e == null ? dummy : e.getPasswordHash()) || e == null || !e.isEnabled())
            throw new ResponseStatusException(UNAUTHORIZED, "员工账号或密码错误，或账号已停用");
        return issue(e, remember);
    }

    Session issue(Employee e, boolean remember) {
        Instant now = Instant.now();
        String token = Jwts.builder().issuer(ISSUER).audience().add(AUDIENCE).and()
                .subject(Long.toString(e.getId())).claim("ver", e.getTokenVersion()).id(UUID.randomUUID().toString())
                .issuedAt(Date.from(now)).expiration(Date.from(now.plusSeconds(remember ? 28800 : 1800)))
                .signWith(key, Jwts.SIG.HS256).compact();
        return new Session(new EmployeeVO(e), token);
    }

    /** 令牌只标识员工和会话版本，岗位以数据库当前值为准。 */
    public Employee current(String header) {
        if (header == null || !header.startsWith("Bearer ")) return null;
        try {
            Claims c = parser.parseSignedClaims(header.substring(7)).getPayload();
            if (c.getExpiration() == null) return null;
            Employee e = mapper.find(Long.parseLong(c.getSubject()));
            return e != null && e.isEnabled() && Objects.equals(c.get("ver", Long.class), e.getTokenVersion()) ? e : null;
        } catch (JwtException | IllegalArgumentException ex) {
            return null;
        }
    }

    /** 当前密码验证通过后，在同一条更新中替换摘要并撤销所有旧会话。 */
    public void password(Employee employee, String current, String next) {
        validatePassword(next);
        if (next.equals(current)) throw new ResponseStatusException(BAD_REQUEST, "新密码不能与当前密码相同");
        Employee stored = mapper.login(employee.getUsername());
        if (current == null || current.length() > 128 || !encoder.matches(current, stored.getPasswordHash()))
            throw new ResponseStatusException(BAD_REQUEST, "当前密码不正确");
        if (mapper.password(employee.getId(), employee.getTokenVersion(), encoder.encode(next)) != 1)
            throw new ResponseStatusException(UNAUTHORIZED, "账号状态已变化，请重新登录");
    }

    public void logout(Employee e) {
        mapper.logout(e.getId(), e.getTokenVersion());
    }

    public List<EmployeeVO> list() {
        return mapper.list().stream().map(EmployeeVO::new).toList();
    }

    public void create(String name, String password, Role role) {
        requireJob(role);
        if (name == null || !name.matches("[a-zA-Z0-9_]{3,24}"))
            throw new ResponseStatusException(BAD_REQUEST, "账号需为 3–24 位字母、数字或下划线");
        validatePassword(password);
        Employee e = new Employee();
        e.setUsername(name);
        e.setPasswordHash(encoder.encode(password));
        e.setRole(role);
        try {
            mapper.insert(e);
        } catch (DuplicateKeyException ex) {
            throw new ResponseStatusException(CONFLICT, "员工账号已存在");
        }
    }

    public void change(long id, Role role, Boolean enabled) {
        requireJob(role);
        if (enabled == null || mapper.change(id, role, enabled) != 1)
            throw new ResponseStatusException(CONFLICT, "员工不存在或不可修改");
    }

    private void validatePassword(String password) {
        if (password == null || password.isBlank() || password.length() < 6 || password.length() > 128)
            throw new ResponseStatusException(BAD_REQUEST, "员工密码需为 6–128 位，不能全为空格");
    }

    private void requireJob(Role role) {
        if (role == null || role == Role.ADMIN) throw new ResponseStatusException(BAD_REQUEST, "请选择普通岗位");
    }
}
