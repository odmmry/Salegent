package com.salegent.controller.user;

import com.salegent.dto.CustomerLoginDTO;
import com.salegent.result.Result;
import com.salegent.service.CustomerService;
import com.salegent.service.CustomerTokenService;
import com.salegent.vo.CustomerVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;

import static com.salegent.service.CustomerTokenService.COOKIE;

/** 顾客通过 HttpOnly Cookie 携带 JWT，响应体只返回公开资料。 */
@RestController
@RequestMapping("/api/user/account")
@Profile("mysql")
@RequiredArgsConstructor
public class CustomerController {
    private final CustomerService service;
    private final CustomerTokenService tokens;

    @PostMapping(value = "/register", consumes = "application/json")
    public ResponseEntity<Result<CustomerVO>> register(@RequestBody CustomerLoginDTO form) {
        return signIn(service.register(form));
    }

    @PostMapping(value = "/login", consumes = "application/json")
    public ResponseEntity<Result<CustomerVO>> login(@RequestBody CustomerLoginDTO form) {
        return signIn(service.login(form));
    }

    private ResponseEntity<Result<CustomerVO>> signIn(CustomerVO customer) {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .header(HttpHeaders.SET_COOKIE, tokens.issue(customer).toString()).body(Result.success(customer));
    }

    /** 允许游客查询当前身份，失效和过期凭据均返回空资料。 */
    @GetMapping("/me")
    public ResponseEntity<Result<CustomerVO>> current(@CookieValue(name = COOKIE, required = false) String token) {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(Result.success(tokens.current(token)));
    }

    @PostMapping(value = "/logout", consumes = "application/json")
    public ResponseEntity<Result<Void>> logout(@CookieValue(name = COOKIE, required = false) String token) {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .header(HttpHeaders.SET_COOKIE, tokens.logout(token).toString()).body(Result.success(null));
    }
}
