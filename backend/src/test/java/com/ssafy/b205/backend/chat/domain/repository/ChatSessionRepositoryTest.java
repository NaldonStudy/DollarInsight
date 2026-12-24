package com.ssafy.b205.backend.chat.domain.repository;

import com.ssafy.b205.backend.config.JpaConfig;
import com.ssafy.b205.backend.chat.domain.entity.ChatSession;
import com.ssafy.b205.backend.chat.domain.entity.ChatTopicType;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.context.annotation.Import;
import org.springframework.data.domain.PageRequest;
import org.springframework.jdbc.core.JdbcTemplate;

import java.time.OffsetDateTime;
import java.time.temporal.ChronoUnit;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

@DataJpaTest(properties = {
        // Hibernate는 시각을 UTC Calendar와 함께 넘기는데 H2는 이를 세션 시간대의 값으로 저장한다. PC 시간대와 무관하도록 UTC로 맞춘다
        "spring.datasource.url=jdbc:h2:mem:chat-session-repo;MODE=PostgreSQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE;TIME ZONE=UTC",
        // PostgreSQL 방언이 만드는 DDL(create cast 등)을 H2가 실행하지 못하므로 테스트용 스키마를 직접 쓴다
        "spring.sql.init.schema-locations=classpath:connection-boundary-schema.sql"
})
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@Import(JpaConfig.class)
class ChatSessionRepositoryTest {

    @Autowired
    ChatSessionRepository repo;

    @Autowired
    JdbcTemplate jdbc;

    @BeforeEach
    void insertOwner() {
        jdbc.update("insert into users(id, uuid, email, nickname, status, created_at, updated_at) values (1, random_uuid(), 'u@example.com', 'u', 'ACTIVE', now(), now())");
    }

    @Test
    @DisplayName("UUID로 조회 시 deletedAt이 null인 세션만 반환한다")
    void findByUuidAndDeletedAtIsNull() {
        ChatSession s = ChatSession.create(1, ChatTopicType.CUSTOM, "t", null, null);
        repo.saveAndFlush(s);
        UUID uuid = s.getUuid();

        s.markDeleted();
        repo.saveAndFlush(s);

        assertThat(repo.findByUuidAndDeletedAtIsNull(uuid)).isEmpty();
    }

    @Test
    @DisplayName("touchUpdatedAt이 updated_at을 갱신한다")
    void touchUpdatedAt() {
        ChatSession s = ChatSession.create(1, ChatTopicType.CUSTOM, "t", null, null);
        repo.saveAndFlush(s);
        OffsetDateTime original = s.getUpdatedAt();

        OffsetDateTime newTs = original.plusMinutes(5).truncatedTo(ChronoUnit.MICROS); // DB의 시각 정밀도
        repo.touchUpdatedAt(s.getId(), newTs);

        ChatSession refreshed = repo.findById(s.getId()).orElseThrow();
        assertThat(refreshed.getUpdatedAt()).isEqualTo(newTs);
    }

    @Test
    @DisplayName("findByUserIdAndDeletedAtIsNull은 삭제되지 않은 세션만 페이지 조회한다")
    void listByUserId() {
        ChatSession alive = ChatSession.create(1, ChatTopicType.CUSTOM, "alive", null, null);
        ChatSession deleted = ChatSession.create(1, ChatTopicType.CUSTOM, "deleted", null, null);
        repo.saveAndFlush(alive);
        repo.saveAndFlush(deleted);
        deleted.markDeleted();
        repo.saveAndFlush(deleted);

        var page = repo.findByUserIdAndDeletedAtIsNull(1, PageRequest.of(0, 10));

        assertThat(page.getTotalElements()).isEqualTo(1);
        assertThat(page.getContent().get(0).getTitle()).isEqualTo("alive");
    }
}
