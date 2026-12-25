package com.salegent.service;

import com.salegent.dto.CustomerLoginDTO;
import com.salegent.vo.CustomerVO;

public interface CustomerService {
    CustomerVO register(CustomerLoginDTO form);
    CustomerVO login(CustomerLoginDTO form);
}
