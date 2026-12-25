package com.salegent.service;

import com.salegent.entity.PaymentInquiry;
import com.salegent.vo.PaymentReviewVO;
import java.util.List;

public interface PaymentInquiryService {
    PaymentReviewVO review(long owner, String id, boolean verify);
    PaymentReviewVO.Ticket open(long owner, String id);
    List<PaymentInquiry> list();
    void reply(String id, String text, long staff);
}
