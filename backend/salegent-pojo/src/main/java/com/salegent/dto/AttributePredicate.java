package com.salegent.dto;

import java.util.List;

/** 仅供 Mapper 绑定，已通过属性定义校验。 */
public record AttributePredicate(String path, String operator, boolean numeric, boolean capacity, List<String> values) {}
