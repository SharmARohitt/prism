"""Pytest configuration and fixtures."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Add backend to path so tests can import prism
sys.path.insert(0, str(Path(__file__).parent.parent))

# Set test environment BEFORE importing prism modules
TEST_DB_PATH = Path(f"test_prism_{os.getpid()}.db")
os.environ["DATABASE_URL"] = os.environ.get(
    "PRISM_TEST_DATABASE_URL", f"sqlite:///{TEST_DB_PATH}"
)
os.environ["GIT_MIRROR_DIR"] = str(
    Path(tempfile.gettempdir()) / f"prism-test-mirrors-{os.getpid()}"
)
os.environ["OLLAMA_BASE_URL"] = "http://localhost:99999"  # Non-existent — tests use stub
os.environ["AUTH_SESSION_SECRET"] = "test-session-secret-with-more-than-thirty-two-characters"
os.environ["WEBHOOK_SECRET"] = "change-me-to-a-random-secret"
os.environ["ALLOW_INSECURE_WEBHOOKS"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

from prism.config import get_settings, reload_settings  # noqa: E402
from prism.database import Base, close_db, get_db, init_db  # noqa: E402
from prism.main import create_app  # noqa: E402

# Force reload settings with test env
reload_settings()


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for the test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="function")
async def db_setup():
    """Initialize a fresh SQLite database for each test."""
    await close_db()
    if TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()

    await init_db()
    yield
    await close_db()

    for path in (TEST_DB_PATH, Path(f"{TEST_DB_PATH}-shm"), Path(f"{TEST_DB_PATH}-wal")):
        if path.exists():
            path.unlink()


@pytest_asyncio.fixture(scope="function")
async def client(db_setup):
    """Create an HTTP test client."""
    from prism.auth import SESSION_COOKIE_NAME, create_session_token

    app = create_app()

    # Start/stop lifespan
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            ac.cookies.set(
                SESSION_COOKIE_NAME,
                create_session_token("Test Admin", get_settings().auth_session_secret),
            )
            yield ac


@pytest_asyncio.fixture
async def db_session(db_setup):
    """Get a database session for direct DB testing."""
    from prism.database import get_session
    async with get_session() as session:
        yield session


@pytest_asyncio.fixture
async def repo(db_session):
    """Create a repository record for database tests."""
    from prism.models import RepoProvider, Repository

    repository = Repository(
        url="https://github.com/example/repo",
        provider=RepoProvider.GITHUB,
        full_name="example/repo",
        default_branch="main",
    )
    db_session.add(repository)
    await db_session.commit()
    await db_session.refresh(repository)
    return repository


@pytest_asyncio.fixture
async def commit(db_session, repo):
    """Create a commit record associated with the test repository."""
    from datetime import datetime, timezone

    from prism.models import Commit

    test_commit = Commit(
        repository_id=repo.id,
        sha="c" * 40,
        message="test commit",
        committed_at=datetime.now(timezone.utc),
    )
    db_session.add(test_commit)
    await db_session.commit()
    await db_session.refresh(test_commit)
    return test_commit


@pytest.fixture
def sample_python_code():
    """Sample Python source code for indexing tests."""
    return '''"""Sample module for testing."""

import os
from typing import Optional


class UserService:
    """Handles user operations."""

    def __init__(self, db):
        self.db = db

    def get_user(self, user_id: int) -> Optional[dict]:
        """Retrieve a user by ID."""
        return self.db.query(user_id)

    def authenticate(self, username: str, password: str) -> bool:
        """Check user credentials."""
        user = self.db.find_by_username(username)
        if user and user.check_password(password):
            return True
        return False


def create_token(user_id: int) -> str:
    """Create an authentication token."""
    import secrets
    return secrets.token_hex(32)


def validate_input(data: dict) -> bool:
    """Validate user input."""
    if not data:
        return False
    return True
'''


@pytest.fixture
def sample_javascript_code():
    """Sample JavaScript source code for indexing tests."""
    return '''import express from "express";
import { authMiddleware } from "./auth.js";

const app = express();

function handleRequest(req, res) {
  const userId = req.params.id;
  const user = getUserById(userId);
  res.json(user);
}

async function getUserById(id) {
  return await db.query(id);
}

export { handleRequest };
'''


@pytest.fixture
def sample_csharp_code():
    """Sample C# source code for indexing tests."""
    return '''using System;
using System.Collections.Generic;

namespace UserService
{
    /// <summary>
    /// Handles user authentication and management.
    /// </summary>
    public class UserManager
    {
        private readonly IUserRepository _repository;

        public UserManager(IUserRepository repository)
        {
            _repository = repository;
        }

        /// <summary>
        /// Authenticate a user with credentials.
        /// </summary>
        public bool Authenticate(string username, string password)
        {
            var user = _repository.FindByUsername(username);
            if (user != null && VerifyPassword(password, user.PasswordHash))
            {
                return true;
            }
            return false;
        }

        /// <summary>
        /// Create an authentication token.
        /// </summary>
        public string CreateToken(int userId)
        {
            var token = System.Guid.NewGuid().ToString();
            return token;
        }

        private bool VerifyPassword(string password, string hash)
        {
            return BCrypt.Net.BCrypt.Verify(password, hash);
        }
    }

    public interface IUserRepository
    {
        User FindByUsername(string username);
        void Save(User user);
    }

    public class User
    {
        public int Id { get; set; }
        public string Username { get; set; }
        public string PasswordHash { get; set; }
    }
}
'''


@pytest.fixture
def mock_git_repo(tmp_path):
    """Create a temporary Git repository for testing."""
    import git

    repo_path = tmp_path / "test-repo"
    repo_path.mkdir()
    repo = git.Repo.init(str(repo_path))

    # Create a sample file
    (repo_path / "app.py").write_text('''
def hello():
    print("Hello, world!")
''')

    # Configure git
    repo.config_writer().set_value("user", "name", "Test User").release()
    repo.config_writer().set_value("user", "email", "test@example.com").release()

    # Add and commit
    repo.index.add(["app.py"])
    repo.index.commit("Initial commit")

    return str(repo_path)
