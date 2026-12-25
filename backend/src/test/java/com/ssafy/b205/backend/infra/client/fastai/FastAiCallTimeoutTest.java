package com.ssafy.b205.backend.infra.client.fastai;

import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.SocketPolicy;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.function.Executable;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

import java.io.IOException;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

/** 실제 FastAiClientConfig 설정으로, 일반 호출의 제한 시간이 스트림용(10분)과 따로 적용되는지 확인한다. */
class FastAiCallTimeoutTest {

    private MockWebServer server;

    @BeforeEach
    void setUp() throws IOException {
        server = new MockWebServer();
        server.start();
    }

    @AfterEach
    void tearDown() throws IOException {
        server.shutdown();
    }

    private void withGateway(java.util.function.Consumer<FastAiGateway> test) {
        new ApplicationContextRunner()
                .withUserConfiguration(FastAiClientConfig.class)
                .withBean(FastAiGateway.class)
                .withPropertyValues(
                        "fastai.base-url=http://localhost:" + server.getPort(),
                        "fastai.connect-timeout-ms=1000",
                        "fastai.read-timeout-ms=600000",
                        "fastai.call-timeout-ms=300",
                        "fastai.ready-warn-after-ms=10000")
                .run(ctx -> test.accept(ctx.getBean(FastAiGateway.class)));
    }

    @Test
    @DisplayName("응답이 없으면 /start, /input, /control은 짧은 제한 시간에 실패한다")
    void blockingCallsFailWithinCallTimeout() {
        withGateway(gateway -> {
            for (Executable call : List.<Executable>of(
                    () -> gateway.start("sid", "hi", 3000, List.of("a")),
                    () -> gateway.sendUserInput("sid", "hi"),
                    () -> gateway.control("sid", "STOP", null))) {
                server.enqueue(new MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE));
                RuntimeException error = assertTimeoutPreemptively(Duration.ofSeconds(3),
                        () -> assertThrows(RuntimeException.class, call));
                assertThat(error).as("연결 오류가 아니라 제한 시간 초과여야 한다").hasCauseInstanceOf(TimeoutException.class);
            }
        });
    }

    @Test
    @DisplayName("스트림에는 일반 호출용 제한 시간이 적용되지 않는다")
    void streamOutlivesCallTimeout() {
        server.enqueue(new MockResponse()
                .setHeader("Content-Type", "text/event-stream")
                .setBodyDelay(900, TimeUnit.MILLISECONDS)
                .setBody("event: message\ndata: late\n\n"));

        withGateway(gateway -> assertThat(gateway.stream("sid").blockFirst(Duration.ofSeconds(5)).data()).isEqualTo("late"));
    }
}
