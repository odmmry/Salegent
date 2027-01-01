package com.salegent.controller.user;

import com.salegent.service.CustomerTokenService;
import com.salegent.vo.CustomerVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import jakarta.servlet.http.HttpServletResponse;

/** 只给需要登录的接口注入已验证的身份，公开商品和登录接口仍允许游客访问。 */
@ControllerAdvice(assignableTypes = {CartController.class, OrderController.class, RefundController.class})
@Profile("mysql")
@RequiredArgsConstructor
public class CustomerIdentityAdvice {
    private final CustomerTokenService tokens;

    @ModelAttribute("owner")
    public CustomerVO owner(@CookieValue(name = CustomerTokenService.COOKIE, required = false) String token,
                            @RequestHeader(name = "X-Expected-Customer", required = false) String expected,
                            HttpServletResponse response) {
        response.setHeader("Cache-Control", "no-store");
        CustomerVO customer = tokens.current(token);
        if (customer == null) throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "请先登录");
        // 仅防止旧页面误用刚切换的 Cookie。归属始终取自已验签的身份。
        if (expected != null && !Long.toString(customer.id()).equals(expected))
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "登录账号已变化，请重新核对");
        return customer;
    }

}
