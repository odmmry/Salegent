package com.salegent.service;

import com.salegent.mapper.CustomerMapper;
import com.salegent.vo.CustomerVO;
import io.jsonwebtoken.*;
import io.jsonwebtoken.security.Keys;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.http.ResponseCookie;
import org.springframework.stereotype.Service;

import javax.crypto.SecretKey;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.Date;
import java.util.UUID;

/** 顾客 JWT 的签发、验签与撤销。管理端不接受此令牌。 */
@Service
@Profile("mysql")
public class CustomerTokenService {
    public static final String COOKIE = "SALEGENT_ACCESS";
    private static final String ISSUER = "salegent-store";
    private static final String AUDIENCE = "salegent-customer";
    private static final Duration LIFETIME = Duration.ofMinutes(30);
    private final CustomerMapper mapper;
    private final boolean secure;
    private final SecretKey key;
    private final JwtParser parser;

    public CustomerTokenService(CustomerMapper mapper, @Value("${salegent.jwt.key}") String secret,
                                @Value("${salegent.jwt.secure}") boolean secure) {
        this.mapper = mapper;
        this.secure = secure;
        this.key = Keys.hmacShaKeyFor(Base64.getDecoder().decode(secret));
        this.parser = Jwts.parser().verifyWith(key).requireIssuer(ISSUER).requireAudience(AUDIENCE)
                .sig().clear().add(Jwts.SIG.HS256).and().build();
    }

    public ResponseCookie issue(CustomerVO customer) {
        Instant now = Instant.now();
        String token = Jwts.builder().issuer(ISSUER).audience().add(AUDIENCE).and()
                .subject(Long.toString(customer.id())).claim("username", customer.username())
                .id(UUID.randomUUID().toString()).issuedAt(Date.from(now))
                .expiration(Date.from(now.plus(LIFETIME))).signWith(key, Jwts.SIG.HS256).compact();
        return cookie(token, LIFETIME);
    }

    /** 只从签名有效且未被撤销的令牌恢复身份。数据库故障直接向上抛出。 */
    public CustomerVO current(String token) {
        Claims claims = verify(token);
        if (claims == null || mapper.revoked(claims.getId())) return null;
        return new CustomerVO(Long.parseLong(claims.getSubject()), claims.get("username", String.class));
    }

    public ResponseCookie logout(String token) {
        Claims claims = verify(token);
        if (claims != null) {
            mapper.revoke(claims.getId(), claims.getExpiration().toInstant().getEpochSecond());
            mapper.cleanExpired(Instant.now().getEpochSecond());
        }
        return cookie("", Duration.ZERO);
    }

    private Claims verify(String token) {
        if (token == null || token.isBlank()) return null;
        try {
            Claims claims = parser.parseSignedClaims(token).getPayload();
            if (claims.getExpiration() == null || claims.getId() == null || claims.getId().length() != 36
                    || claims.get("username", String.class) == null || Long.parseLong(claims.getSubject()) <= 0) {
                return null;
            }
            return claims;
        } catch (JwtException | IllegalArgumentException ex) {
            return null;
        }
    }

    private ResponseCookie cookie(String value, Duration lifetime) {
        return ResponseCookie.from(COOKIE, value).httpOnly(true).secure(secure)
                .sameSite("Lax").path("/api/user").maxAge(lifetime).build();
    }
}
