package com.salegent.controller;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import com.salegent.service.CustomerTokenService;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import jakarta.servlet.http.Cookie;
import org.springframework.beans.factory.annotation.Value;
import java.util.*;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.transaction.annotation.Transactional;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class CustomerIT {
    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate jdbc;
    private static final String BASE = "/api/user/account/";

    private ResultActions submit(String action, String name, String password) throws Exception {
        return mvc.perform(post(BASE + action).contentType("application/json")
                .content("{\"username\":\"" + name + "\",\"password\":\"" + password + "\"}"));
    }

    @Test
    void registrationAndLogin() throws Exception {
        submit("register", "test_user_a", "short").andExpect(status().isBadRequest());
        submit("register", "test_user_a", "local-test-123").andExpect(status().isOk())
                .andExpect(jsonPath("$.data.id").isNumber()).andExpect(jsonPath("$.data.passwordHash").doesNotExist());
        assertNotEquals("local-test-123", jdbc.queryForObject(
                "SELECT password_hash FROM customer WHERE username='test_user_a'", String.class));
        submit("register", "TEST_USER_A", "other-password").andExpect(status().isConflict());
        submit("login", "test_user_a", "wrong-password").andExpect(status().isUnauthorized());
        submit("login", "TEST_USER_A", "local-test-123").andExpect(status().isOk())
                .andExpect(jsonPath("$.data.username").value("test_user_a"));
    }

    @Value("${salegent.jwt.key}") private String key;

    private Cookie issued(ResultActions action) throws Exception {
        var result = action.andExpect(status().isOk())
                .andExpect(cookie().httpOnly(CustomerTokenService.COOKIE, true))
                .andExpect(cookie().maxAge(CustomerTokenService.COOKIE, 1800)).andReturn();
        assertNull(result.getRequest().getSession(false));
        return result.getResponse().getCookie(CustomerTokenService.COOKIE);
    }

    @Test
    void logoutRevokesOnlyThisToken() throws Exception {
        Cookie a = issued(submit("register","session_a","local-test-123"));
        Cookie second = issued(submit("login","session_a","local-test-123"));
        Cookie b = issued(submit("register","session_b","local-test-123"));
        mvc.perform(get(BASE + "me").cookie(a).param("username","session_b"))
                .andExpect(jsonPath("$.data.username").value("session_a"));
        mvc.perform(get("/api/admin/listing/catalog").cookie(a)).andExpect(status().isUnauthorized());
        for (int i = 0; i < 2; i++) {
            mvc.perform(post(BASE + "logout").cookie(a).contentType("application/json").content("{}"))
                    .andExpect(status().isOk()).andExpect(cookie().maxAge(CustomerTokenService.COOKIE, 0));
            mvc.perform(get(BASE + "me").cookie(a)).andExpect(jsonPath("$.data").doesNotExist());
        }
        mvc.perform(get(BASE + "me")).andExpect(jsonPath("$.data").doesNotExist());
        mvc.perform(get(BASE + "me").cookie(second)).andExpect(jsonPath("$.data.username").value("session_a"));
        mvc.perform(get(BASE + "me").cookie(b)).andExpect(jsonPath("$.data.username").value("session_b"));
    }

    @Test
    void rejectsTamperingAndExpiredTokens() throws Exception {
        Cookie valid = issued(submit("register","jwt_check","local-test-123"));
        String value = valid.getValue();
        int pos = value.lastIndexOf('.') + 1;
        String modified = value.substring(0, pos) + (value.charAt(pos) == 'A' ? 'B' : 'A') + value.substring(pos + 1);
        String expired = Jwts.builder().issuer("salegent-store").audience().add("salegent-customer").and()
                .subject("1").claim("username","test").id(UUID.randomUUID().toString())
                .expiration(new Date(System.currentTimeMillis() - 60000))
                .signWith(Keys.hmacShaKeyFor(Base64.getDecoder().decode(key)), Jwts.SIG.HS256).compact();
        for (String invalid : List.of(modified, expired, "invalid")) {
            mvc.perform(get(BASE + "me").cookie(new Cookie(CustomerTokenService.COOKIE, invalid)))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.data").doesNotExist());
        }
    }
}
