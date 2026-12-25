package com.salegent.service.impl;

import com.salegent.dto.CustomerLoginDTO;
import com.salegent.entity.Customer;
import com.salegent.mapper.CustomerMapper;
import com.salegent.service.CustomerService;
import com.salegent.vo.CustomerVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.security.crypto.password.Pbkdf2PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;

import static org.springframework.http.HttpStatus.*;

/** 注册和登录共用账号规则。密码保留原始空格，数据库只保存加盐后的摘要。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class CustomerServiceImpl implements CustomerService {
    private final CustomerMapper mapper;
    private final Pbkdf2PasswordEncoder encoder = Pbkdf2PasswordEncoder.defaultsForSpringSecurity_v5_8();
    private final String dummyHash = encoder.encode("unused");

    @Override
    public CustomerVO register(CustomerLoginDTO form) {
        Customer customer = new Customer();
        customer.setUsername(validate(form));
        customer.setPasswordHash(encoder.encode(form.getPassword()));
        try {
            mapper.insert(customer);
        } catch (DuplicateKeyException e) {
            throw new ResponseStatusException(CONFLICT, "用户名已被使用，请登录或更换用户名");
        }
        return new CustomerVO(customer.getId(), customer.getUsername());
    }

    @Override
    public CustomerVO login(CustomerLoginDTO form) {
        Customer customer = mapper.findByUsername(validate(form));
        // 未找到账号时也执行一次密码比对，统一失败响应。
        boolean matched = encoder.matches(form.getPassword(), customer == null ? dummyHash : customer.getPasswordHash());
        if (customer == null || !matched) throw new ResponseStatusException(UNAUTHORIZED, "用户名或密码错误");
        return new CustomerVO(customer.getId(), customer.getUsername());
    }

    private String validate(CustomerLoginDTO form) {
        String name = form.getUsername() == null ? "" : form.getUsername().strip();
        if (!name.matches("[a-zA-Z0-9_]{3,24}"))
            throw new ResponseStatusException(BAD_REQUEST, "用户名需为 3 到 24 位字母、数字或下划线");
        String password = form.getPassword();
        if (password == null || password.isBlank() || password.length() < 8 || password.length() > 128)
            throw new ResponseStatusException(BAD_REQUEST, "密码需为 8 到 128 位，不能全为空格");
        return name;
    }
}
