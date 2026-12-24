package com.ssafy.b205.backend.auth.application;

import com.ssafy.b205.backend.infra.client.google.GoogleOAuthProperties;
import com.ssafy.b205.backend.infra.client.kakao.KakaoOAuthProperties;
import com.ssafy.b205.backend.user.application.UserService;
import com.ssafy.b205.backend.user.domain.entity.User;
import com.ssafy.b205.backend.user.domain.repository.UserRepository;
import com.zaxxer.hikari.HikariDataSource;
import okhttp3.mockwebserver.Dispatcher;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.RecordedRequest;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.reactive.function.client.ClientRequest;
import org.springframework.web.reactive.function.client.WebClient;

import javax.sql.DataSource;
import java.io.IOException;
import java.net.URI;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

/** 소셜 로그인이 카카오/구글 응답을 기다리는 동안 DB 커넥션을 쥐는지 확인한다. 모든 외부 요청은 로컬 가짜 서버로 간다. */
@DataJpaTest(properties = {
        "spring.datasource.url=jdbc:h2:mem:oauth-boundary;MODE=PostgreSQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE",
        "spring.datasource.hikari.maximum-pool-size=1",
        "spring.datasource.hikari.connection-timeout=500",
        "spring.sql.init.schema-locations=classpath:connection-boundary-schema.sql",
        "app.oauth.google.client-id=test-client-id",
        "app.oauth.google.token-uri=http://provider.test/token",
        "app.oauth.google.user-info-uri=http://provider.test/userinfo"
})
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@Transactional(propagation = Propagation.NOT_SUPPORTED)
@Import({OAuthLoginService.class, OAuthLoginConnectionBoundaryTest.Clients.class})
class OAuthLoginConnectionBoundaryTest {

    private static final MockWebServer PROVIDER = new MockWebServer();
    private static volatile String slowPath;
    private static volatile CountDownLatch reached;
    private static volatile CountDownLatch release;

    static {
        PROVIDER.setDispatcher(new Dispatcher() {
            @Override
            public MockResponse dispatch(RecordedRequest request) throws InterruptedException {
                if (request.getPath().equals(slowPath)) {
                    reached.countDown();
                    release.await(10, TimeUnit.SECONDS);
                }
                String body = switch (request.getPath()) {
                    case "/oauth/token", "/token" -> "{\"access_token\":\"test-access\"}";
                    case "/v2/user/me" -> "{\"id\":77,\"kakao_account\":{\"email\":\"new@example.com\"}}";
                    default -> "{\"sub\":\"77\",\"email\":\"new@example.com\",\"name\":\"n\"}";
                };
                return new MockResponse().setHeader("Content-Type", "application/json").setBody(body);
            }
        });
        try {
            PROVIDER.start(); // 임의 포트
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    @TestConfiguration
    @EnableConfigurationProperties({KakaoOAuthProperties.class, GoogleOAuthProperties.class})
    static class Clients {
        /** 호스트가 무엇이든 경로만 남겨 로컬 가짜 서버로 보낸다. */
        private static WebClient local() {
            return WebClient.builder().filter((req, next) -> next.exchange(ClientRequest.from(req)
                    .url(URI.create("http://localhost:" + PROVIDER.getPort() + req.url().getPath())).build())).build();
        }

        @Bean WebClient kakaoWebClient() { return local(); }
        @Bean WebClient googleWebClient() { return local(); }
    }

    @AfterAll
    static void stop() throws IOException {
        PROVIDER.shutdown();
    }

    @Autowired OAuthLoginService service;
    @Autowired UserRepository userRepository;
    @Autowired JdbcTemplate jdbc;
    @Autowired DataSource dataSource;
    @MockitoBean UserService userService;
    @MockitoBean SessionService sessionService;

    @BeforeEach
    void setUp() {
        slowPath = null;
        reached = new CountDownLatch(1);
        release = new CountDownLatch(1);
        when(userService.signup(anyString(), anyString(), anyString())).thenAnswer(inv -> userRepository.save(
                User.builder().email(inv.getArgument(0)).nickname(inv.getArgument(1)).build()));
        when(userService.createAccessFor(any(), any())).thenAnswer(inv -> "access-" + inv.<User>getArgument(0).getUuid());
        when(sessionService.issueRefreshAndStore(anyString(), any())).thenReturn("refresh");
    }

    @AfterEach
    void cleanUp() {
        release.countDown();
        jdbc.update("delete from user_oauth_account");
        jdbc.update("delete from users");
    }

    @ParameterizedTest(name = "{0} {1}")
    @CsvSource({"kakao,/oauth/token", "kakao,/v2/user/me", "google,/token", "google,/userinfo"})
    @DisplayName("소셜 로그인 서버를 기다리는 동안 DB 커넥션을 쥐지 않는다")
    void otherQueriesWorkWhileWaitingForProvider(String provider, String path) throws Exception {
        slowPath = path;

        CompletableFuture<Void> login = CompletableFuture.runAsync(() -> login(provider));
        assertThat(reached.await(5, TimeUnit.SECONDS)).isTrue();

        int activeWhileWaiting = dataSource.unwrap(HikariDataSource.class).getHikariPoolMXBean().getActiveConnections();
        try {
            assertThatCode(() -> userRepository.existsByEmailIgnoreCaseAndDeletedAtIsNull("u@example.com"))
                    .doesNotThrowAnyException();
            assertThat(activeWhileWaiting).isZero();
        } finally {
            release.countDown();
        }
        login.get(5, TimeUnit.SECONDS);
    }

    @ParameterizedTest
    @ValueSource(strings = {"kakao", "google"})
    @DisplayName("처음 로그인하면 가입과 연동을 저장하고, 다시 로그인하면 같은 사용자로 발급한다")
    void signsUpThenReusesLinkedUser(String provider) {
        String first = login(provider);
        String second = login(provider); // 연동 계정의 지연 로딩 User를 읽는 경로

        UUID uuid = jdbc.queryForObject("select uuid from users", UUID.class);
        assertThat(first).isEqualTo("access-" + uuid);
        assertThat(second).isEqualTo(first);
        assertThat(count("user_oauth_account")).isEqualTo(1);
    }

    @Test
    @DisplayName("토큰 저장이 실패하면 가입과 연동도 함께 롤백된다")
    void rollsBackSignupWhenTokenIssueFails() {
        when(sessionService.issueRefreshAndStore(anyString(), any())).thenThrow(new IllegalStateException("fail"));

        assertThatThrownBy(() -> login("kakao")).isInstanceOf(IllegalStateException.class);

        assertThat(count("users")).isZero();
        assertThat(count("user_oauth_account")).isZero();
    }

    private String login(String provider) {
        var tokens = provider.equals("kakao")
                ? service.loginWithKakao("code", "app://callback", "dev")
                : service.loginWithGoogle("code", "app://callback", "verifier", "dev");
        return tokens.getAccessToken();
    }

    private int count(String table) {
        return jdbc.queryForObject("select count(*) from " + table, Integer.class);
    }
}
