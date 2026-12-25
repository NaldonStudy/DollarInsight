package com.ssafy.b205.backend.infra.client.fastai;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.ConstructorBinding;

/** 기본값은 application.yml 한 곳에서 정한다. */
@ConfigurationProperties(prefix = "fastai")
public class FastAiProperties {

    private final String baseUrl;
    private final int connectTimeoutMs;
    private final int readTimeoutMs; // SSE 스트림용
    private final int callTimeoutMs; // /start, /input, /control 일반 호출용
    private final int readyWarnAfterMs; // 스트림의 ready 이벤트가 이보다 늦으면 경고 로그

    @ConstructorBinding
    public FastAiProperties(String baseUrl, int connectTimeoutMs, int readTimeoutMs,
                            int callTimeoutMs, int readyWarnAfterMs) {
        this.baseUrl = baseUrl;
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
        this.callTimeoutMs = requirePositive("fastai.call-timeout-ms", callTimeoutMs);
        this.readyWarnAfterMs = requirePositive("fastai.ready-warn-after-ms", readyWarnAfterMs);
    }

    /** 설정이 빠지면 0으로 바인딩되므로 누락도 여기서 걸린다. */
    private static int requirePositive(String name, int value) {
        if (value <= 0) {
            throw new IllegalArgumentException(name + "는 1 이상이어야 합니다. 현재 값: " + value);
        }
        return value;
    }

    public String getBaseUrl() { return baseUrl; }
    public int getConnectTimeoutMs() { return connectTimeoutMs; }
    public int getReadTimeoutMs() { return readTimeoutMs; }
    public int getCallTimeoutMs() { return callTimeoutMs; }
    public int getReadyWarnAfterMs() { return readyWarnAfterMs; }
}
