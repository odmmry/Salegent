package com.salegent.vo;

import com.salegent.entity.Category;
import java.util.List;

/** 面向选品的有界目录，next 为空时到达末页。 */
public record CandidatePageVO(List<Category> categories, List<ProductVO> groups, String next) {}
