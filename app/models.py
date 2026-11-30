import uuid
from enum import StrEnum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Index,
    JSON,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Enum,
    text
)
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.orm import relationship, DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import func


class Base(AsyncAttrs, DeclarativeBase):
    pass


class UserRoleEnum(StrEnum):
    student = 'student'
    mentor = 'mentor'
    curator = 'curator'
    admin = 'admin'


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[UserRoleEnum] = mapped_column(Enum(UserRoleEnum), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    password_reset_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_reset_expires: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    balance: Mapped[float] = mapped_column(Float, default=1000.0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_verification_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    email_verification_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_reset_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    password_reset_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_reset_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_reset_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    telegram_reset_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    session_version: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (Index("ix_users_email_lower", func.lower(email), unique=True),)

    student: Mapped["Student"] = relationship(back_populates="user", uselist=False)
    mentor: Mapped["Mentor"] = relationship(back_populates="user", uselist=False)
    cart: Mapped["Cart"] = relationship(back_populates="user", uselist=False)
    purchases: Mapped[list["Purchase"]] = relationship(back_populates="curator")


class StudentStateEnum(StrEnum):
    registered = 'registered'
    joined_chat = 'joined_chat'
    active = 'active'
    left = 'left'


class Student(Base):
    __tablename__ = "students"

    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    institute: Mapped[str | None] = mapped_column(String(255), nullable=True)
    study_course: Mapped[int | None] = mapped_column(Integer, nullable=True)
    study_group: Mapped[str | None] = mapped_column(String(50), nullable=True)
    vk_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    tg_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[StudentStateEnum] = mapped_column(Enum(StudentStateEnum), default=StudentStateEnum.registered)
    available_day: Mapped[str | None] = mapped_column(String(20), nullable=True)

    photo_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    photo_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    photo_size: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="student")
    student_groups: Mapped[list["StudentGroup"]] = relationship("StudentGroup", back_populates="student")
    lesson_feedbacks: Mapped[list["LessonFeedback"]] = relationship(
        "LessonFeedback", back_populates="student"
    )
    mentor_feedbacks: Mapped[list["MentorFeedback"]] = relationship(
        "MentorFeedback", back_populates="student"
    )
    achievements: Mapped[list["StudentAchievement"]] = relationship(
        "StudentAchievement", back_populates="student"
    )
    test_attempts: Mapped[list["TestAttempt"]] = relationship("TestAttempt", back_populates="student")
    block_scores: Mapped[list["StudentBlockScore"]] = relationship(
        "StudentBlockScore", back_populates="student"
    )


class Mentor(Base):
    __tablename__ = "mentors"

    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    institute: Mapped[str | None] = mapped_column(String(255), nullable=True)
    vk_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    tg_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    # день блока 1: вторник / среда / четверг
    available_day: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # день блока 2: вторник / среда / четверг
    block2_day: Mapped[str | None] = mapped_column(String(20), nullable=True)

    photo_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    photo_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    photo_size: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="mentor")
    mentor_groups: Mapped[list["MentorGroup"]] = relationship("MentorGroup", back_populates="mentor")
    issued_achievements: Mapped[list["StudentAchievement"]] = relationship(
        "StudentAchievement", back_populates="issued_by_mentor"
    )
    mentor_feedbacks: Mapped[list["MentorFeedback"]] = relationship("MentorFeedback", back_populates="mentor")


class Block(Base):
    __tablename__ = "blocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    groups: Mapped[list["Group"]] = relationship("Group", back_populates="block")
    student_groups: Mapped[list["StudentGroup"]] = relationship("StudentGroup", back_populates="block")
    lessons: Mapped[list["Lesson"]] = relationship("Lesson", back_populates="block")
    student_block_scores: Mapped[list["StudentBlockScore"]] = relationship(
        "StudentBlockScore", back_populates="block"
    )


class Group(Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    block_id: Mapped[int] = mapped_column(Integer, ForeignKey("blocks.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    block: Mapped['Block'] = relationship("Block", back_populates="groups")
    mentor_groups: Mapped[list["MentorGroup"]] = relationship("MentorGroup", back_populates="group")
    student_groups: Mapped[list["StudentGroup"]] = relationship("StudentGroup", back_populates="group")


class MentorGroup(Base):
    __tablename__ = "mentor_group"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mentor_id: Mapped[int] = mapped_column(Integer, ForeignKey("mentors.user_id", ondelete="CASCADE"))
    group_id: Mapped[int] = mapped_column(Integer, ForeignKey("groups.id", ondelete="CASCADE"))

    mentor: Mapped["Mentor"] = relationship("Mentor", back_populates="mentor_groups")
    group: Mapped["Group"] = relationship("Group", back_populates="mentor_groups")


class StudentGroup(Base):
    __tablename__ = "student_group"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.user_id", ondelete="CASCADE"))
    group_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("groups.id", ondelete="SET NULL"))
    block_id: Mapped[int] = mapped_column(Integer, ForeignKey("blocks.id"))

    student: Mapped["Student"] = relationship("Student", back_populates="student_groups")
    group: Mapped["Group"] = relationship("Group", back_populates="student_groups")
    block: Mapped["Block"] = relationship("Block", back_populates="student_groups")


class Lesson(Base):
    __tablename__ = "lessons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    unlock_datetime: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    content_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    content_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    content_size: Mapped[int | None] = mapped_column(Integer, nullable=True)

    block_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("blocks.id", ondelete="CASCADE"), nullable=True
    )

    block: Mapped["Block"] = relationship("Block", back_populates="lessons")
    tests: Mapped[list["LessonTest"]] = relationship("LessonTest", back_populates="lesson")
    feedbacks: Mapped[list["LessonFeedback"]] = relationship("LessonFeedback", back_populates="lesson")
    test_attempts: Mapped[list["TestAttempt"]] = relationship("TestAttempt", back_populates="lesson")


class LessonTest(Base):
    __tablename__ = "lesson_tests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lesson_id: Mapped[int] = mapped_column(Integer, ForeignKey("lessons.id", ondelete="CASCADE"))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    correct_answer: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[dict | None] = mapped_column(JSON)

    lesson: Mapped["Lesson"] = relationship("Lesson", back_populates="tests")
    test_answers: Mapped[list["TestAnswer"]] = relationship("TestAnswer", back_populates="question")


class LessonFeedback(Base):
    __tablename__ = "lesson_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.user_id", ondelete="CASCADE"))
    lesson_id: Mapped[int] = mapped_column(Integer, ForeignKey("lessons.id", ondelete="CASCADE"))
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    student: Mapped["Student"] = relationship("Student", back_populates="lesson_feedbacks")
    lesson: Mapped["Lesson"] = relationship("Lesson", back_populates="feedbacks")


class MentorFeedback(Base):
    __tablename__ = "mentor_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.user_id", ondelete="CASCADE"))
    mentor_id: Mapped[int] = mapped_column(Integer, ForeignKey("mentors.user_id", ondelete="CASCADE"))
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    student: Mapped["Student"] = relationship("Student", back_populates="mentor_feedbacks")
    mentor: Mapped["Mentor"] = relationship("Mentor", back_populates="mentor_feedbacks")


class Achievement(Base):
    __tablename__ = "achievements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    student_achievements: Mapped[list["StudentAchievement"]] = relationship(
        "StudentAchievement", back_populates="achievement"
    )


class StudentAchievement(Base):
    __tablename__ = "student_achievements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.user_id", ondelete="CASCADE"))
    achievement_id: Mapped[int] = mapped_column(Integer, ForeignKey("achievements.id", ondelete="CASCADE"))
    issued_by_mentor_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("mentors.user_id"), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    student: Mapped["Student"] = relationship("Student", back_populates="achievements")
    achievement: Mapped["Achievement"] = relationship("Achievement", back_populates="student_achievements")
    issued_by_mentor: Mapped["Mentor"] = relationship("Mentor", back_populates="issued_achievements")


class TestAttempt(Base):
    __tablename__ = "test_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.user_id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_score: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (Index("ix_test_attempts_student_lesson_finished", student_id, lesson_id, finished_at),)

    student: Mapped["Student"] = relationship("Student", back_populates="test_attempts")
    lesson: Mapped["Lesson"] = relationship("Lesson", back_populates="test_attempts")
    answers: Mapped[list["TestAnswer"]] = relationship("TestAnswer", back_populates="attempt")


class TestAnswer(Base):
    __tablename__ = "test_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(Integer, ForeignKey("test_attempts.id", ondelete="CASCADE"), nullable=False)
    question_id: Mapped[int] = mapped_column(Integer, ForeignKey("lesson_tests.id", ondelete="CASCADE"), nullable=False)
    selected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_correct: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    attempt: Mapped["TestAttempt"] = relationship("TestAttempt", back_populates="answers")
    question: Mapped["LessonTest"] = relationship("LessonTest", back_populates="test_answers")


class StudentBlockScore(Base):
    __tablename__ = "student_block_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.user_id", ondelete="CASCADE"), nullable=False
    )
    block_id: Mapped[int] = mapped_column(Integer, ForeignKey("blocks.id", ondelete="CASCADE"), nullable=False)
    day1: Mapped[int | None] = mapped_column(Integer, nullable=True)
    day2: Mapped[int | None] = mapped_column(Integer, nullable=True)
    day3: Mapped[int | None] = mapped_column(Integer, nullable=True)
    characteristic: Mapped[str | None] = mapped_column(Text, nullable=True)
    dropout: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        server_onupdate=func.now()  # CHECK THIS
    )

    __table_args__ = (
        UniqueConstraint("student_id", "block_id", name="uq_student_block_scores_student_block"),
    )

    student: Mapped["Student"] = relationship("Student", back_populates="block_scores")
    block: Mapped["Block"] = relationship("Block", back_populates="student_block_scores")


class GroupLessonSchedule(Base):
    __tablename__ = "group_lesson_schedules"

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    lesson_id: Mapped[int] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), primary_key=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    homework_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("homework_due_at >= ends_at", name="ck_schedule_homework_deadline"),
    )


class StudentLessonHistory(Base):
    __tablename__ = "student_lesson_history"

    student_id: Mapped[int] = mapped_column(ForeignKey("students.user_id", ondelete="CASCADE"), primary_key=True)
    lesson_id: Mapped[int] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), primary_key=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    homework_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LessonAttendance(Base):
    __tablename__ = "lesson_attendance"

    student_id: Mapped[int] = mapped_column(ForeignKey("students.user_id", ondelete="CASCADE"), primary_key=True)
    lesson_id: Mapped[int] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), primary_key=True)
    points: Mapped[int] = mapped_column(Integer)
    marked_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("points >= 0", name="ck_lesson_attendance_points"),)


class StreakRestoration(Base):
    __tablename__ = "streak_restorations"

    student_id: Mapped[int] = mapped_column(ForeignKey("students.user_id", ondelete="CASCADE"), primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    lesson_id: Mapped[int | None] = mapped_column(ForeignKey("lessons.id", ondelete="SET NULL"))
    restored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("attempt BETWEEN 1 AND 3", name="ck_streak_restoration_attempt"),
        UniqueConstraint("student_id", "lesson_id", name="uq_streak_restoration_lesson"),
    )


class TelegramChallenge(Base):
    __tablename__ = "telegram_challenges"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_version: Mapped[int | None] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_label: Mapped[str | None] = mapped_column(String(255))
    invalid_code_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class AccountLinkMail(Base):
    __tablename__ = "account_link_mail"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(43))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    __table_args__ = (CheckConstraint("purpose IN ('verify', 'reset')", name="ck_account_link_mail_purpose"),)


class PasswordChangeNotification(Base):
    __tablename__ = "password_change_notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)
    description: Mapped[str] = mapped_column(Text)
    price: Mapped[float] = mapped_column(Float)
    image_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    image_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    max_per_user: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = без ограничений
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CartItem(Base):
    __tablename__ = "cart_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cart_id: Mapped[str] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    cart: Mapped["Cart"] = relationship("Cart", back_populates="items")
    product: Mapped["Product"] = relationship("Product")


class Cart(Base):
    __tablename__ = "carts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), unique=True)
    share_token: Mapped[str] = mapped_column(String, unique=True, default=lambda: str(uuid.uuid4()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped["User"] = relationship("User", back_populates="cart")
    items: Mapped[list["CartItem"]] = relationship("CartItem", back_populates="cart")


class Purchase(Base):
    __tablename__ = "purchases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    curator_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"))
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    total_price: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String, default="pending")
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    curator: Mapped["User"] = relationship("User", back_populates="purchases")
    product: Mapped["Product"] = relationship("Product")
