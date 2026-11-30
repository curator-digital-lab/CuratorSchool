import asyncio

from sqlalchemy import text

from app.db import engine
from app.models import Base


async def migrate():
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(692940178)"))
        await connection.run_sync(Base.metadata.create_all)
        if await connection.scalar(text("""
            INSERT INTO blocks (id, name) VALUES (1, 'Блок 1'), (2, 'Блок 2')
            ON CONFLICT (id) DO NOTHING RETURNING id
        """)):
            await connection.execute(text("""
                SELECT setval(
                    pg_get_serial_sequence('blocks', 'id'),
                    GREATEST((SELECT max(id) FROM blocks), nextval(pg_get_serial_sequence('blocks', 'id')))
                )
            """))
        await connection.execute(text("""
            ALTER TABLE telegram_challenges
                ADD COLUMN IF NOT EXISTS telegram_label varchar(255),
                ADD COLUMN IF NOT EXISTS invalid_code_attempts integer NOT NULL DEFAULT 0
        """))
        await connection.execute(text("""
            ALTER TABLE users
                ADD COLUMN IF NOT EXISTS email_verified_at timestamptz,
                ADD COLUMN IF NOT EXISTS email_verification_digest varchar(64),
                ADD COLUMN IF NOT EXISTS email_verification_sent_at timestamptz,
                ADD COLUMN IF NOT EXISTS password_reset_digest varchar(64),
                ADD COLUMN IF NOT EXISTS password_reset_deadline timestamptz,
                ADD COLUMN IF NOT EXISTS password_reset_requested_at timestamptz,
                ADD COLUMN IF NOT EXISTS telegram_reset_digest varchar(64),
                ADD COLUMN IF NOT EXISTS telegram_reset_deadline timestamptz,
                ADD COLUMN IF NOT EXISTS telegram_id bigint,
                ADD COLUMN IF NOT EXISTS session_version integer NOT NULL DEFAULT 0
        """))
        if await connection.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'users'::regclass
                           AND attname = 'password_reset_via_telegram' AND NOT attisdropped)
        """)):
            await connection.execute(text("""
                UPDATE users SET telegram_reset_digest = password_reset_digest,
                                 telegram_reset_deadline = password_reset_deadline,
                                 password_reset_digest = NULL, password_reset_deadline = NULL,
                                 password_reset_via_telegram = false
                WHERE password_reset_via_telegram
            """))
        duplicate = await connection.scalar(text("""
            SELECT 1 FROM users GROUP BY lower(email) HAVING count(*) > 1 LIMIT 1
        """))
        if duplicate:
            raise RuntimeError("В users есть адреса, отличающиеся только регистром. Устраните дубликаты перед миграцией.")
        for name, expression in (
            ("ix_users_email_lower", "lower(email)"),
            ("users_email_verification_digest_key", "email_verification_digest"),
            ("users_password_reset_digest_key", "password_reset_digest"),
            ("users_telegram_reset_digest_key", "telegram_reset_digest"),
            ("users_telegram_id_key", "telegram_id"),
        ):
            await connection.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON users ({expression})"))
        await connection.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_test_attempts_student_lesson_finished
            ON test_attempts (student_id, lesson_id, finished_at)
        """))
        # До перехода на bigint журнал прибавлял к итогу только первые три занятия.
        total_type = await connection.scalar(text("""
            SELECT atttypid::regtype::text FROM pg_attribute
            WHERE attrelid = 'student_block_scores'::regclass AND attname = 'total'
        """))
        if total_type == "integer":
            await connection.execute(text("ALTER TABLE student_block_scores ALTER COLUMN total TYPE bigint"))
            await connection.execute(text("""
                INSERT INTO student_block_scores (student_id, block_id, total)
                SELECT a.student_id, l.block_id, sum(a.points)
                FROM lesson_attendance a
                JOIN (SELECT id, block_id, row_number() OVER (PARTITION BY block_id ORDER BY id) AS position
                      FROM lessons WHERE block_id IN (1, 2)) l ON l.id = a.lesson_id
                WHERE l.position > 3
                GROUP BY a.student_id, l.block_id
                ON CONFLICT (student_id, block_id) DO UPDATE
                SET total = student_block_scores.total + EXCLUDED.total
            """))
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(migrate())
