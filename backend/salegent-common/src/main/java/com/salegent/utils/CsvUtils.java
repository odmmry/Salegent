package com.salegent.utils;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import org.apache.commons.csv.CSVFormat;
import org.apache.commons.csv.CSVParser;
import org.apache.commons.csv.CSVRecord;
import java.io.BufferedReader;

/** 按指定主键读取 CSV，保留文件顺序，拒绝空键与重复键。 */
public final class CsvUtils {
    private CsvUtils() {}

    public static Map<String, Map<String, String>> read(Path path, String key) throws IOException {
        Map<String, Map<String, String>> rows = new LinkedHashMap<>();
        CSVFormat format = CSVFormat.DEFAULT.builder().setHeader().setSkipHeaderRecord(true).get();
        try (BufferedReader input = Files.newBufferedReader(path); CSVParser records = format.parse(input)) {
            for (CSVRecord record : records) {
                String id = record.get(key);
                if (id.isBlank() || rows.putIfAbsent(id, record.toMap()) != null) {
                    throw new IllegalArgumentException(path + " 空或重复 " + key + " " + id);
                }
            }
        }
        return rows;
    }
}
