package com.ssafy.b205.backend.infra.client.fastai;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.env.YamlPropertySourceLoader;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.core.io.FileSystemResource;

import java.io.IOException;
import java.io.UncheckedIOException;

import static org.assertj.core.api.Assertions.assertThat;

/** 테스트용 application.yml이 아니라 운영 설정 파일(src/main)을 읽어 검사한다. */
class FastAiPropertiesTest {

    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withInitializer(FastAiPropertiesTest::loadMainYaml)
            .withUserConfiguration(FastAiClientConfig.class);

    @Test
    @DisplayName("운영 설정 파일의 기본 제한 시간이 바인딩된다")
    void bindsDefaultsFromMainYaml() {
        runner.run(ctx -> {
            assertThat(ctx).hasNotFailed();
            assertThat(ctx.getBean(FastAiProperties.class).getCallTimeoutMs()).isEqualTo(20_000);
            assertThat(ctx.getBean(FastAiProperties.class).getReadTimeoutMs()).isEqualTo(600_000);
            assertThat(ctx.getBean(FastAiProperties.class).getReadyWarnAfterMs()).isEqualTo(10_000);
        });
    }

    @Test
    @DisplayName("FASTAI_CALL_TIMEOUT_MS로 일반 호출 제한 시간을 바꿀 수 있다")
    void overridesCallTimeout() {
        runner.withPropertyValues("FASTAI_CALL_TIMEOUT_MS=5000").run(ctx ->
                assertThat(ctx.getBean(FastAiProperties.class).getCallTimeoutMs()).isEqualTo(5_000));
    }

    @ParameterizedTest
    @ValueSource(strings = {"0", "-1"})
    @DisplayName("일반 호출 제한 시간이 0 이하면 설정 이름을 알리며 기동에 실패한다")
    void rejectsNonPositiveCallTimeout(String value) {
        runner.withPropertyValues("FASTAI_CALL_TIMEOUT_MS=" + value).run(ctx ->
                assertThat(ctx).getFailure().rootCause().hasMessageContaining("fastai.call-timeout-ms").hasMessageContaining(value));
    }

    @Test
    @DisplayName("일반 호출 제한 시간 설정이 없어도 설정 이름을 알리며 기동에 실패한다")
    void rejectsMissingCallTimeout() {
        new ApplicationContextRunner().withUserConfiguration(FastAiClientConfig.class)
                .withPropertyValues("fastai.base-url=http://localhost", "fastai.connect-timeout-ms=1000", "fastai.read-timeout-ms=1000")
                .run(ctx -> assertThat(ctx).getFailure().rootCause().hasMessageContaining("fastai.call-timeout-ms"));
    }

    private static void loadMainYaml(ConfigurableApplicationContext ctx) {
        try {
            new YamlPropertySourceLoader().load("main", new FileSystemResource("src/main/resources/application.yml"))
                    .forEach(ctx.getEnvironment().getPropertySources()::addLast);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
