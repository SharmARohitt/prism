"""Tests for the Tree-sitter code indexing engine."""

import pytest

from prism.core.indexer import (
    CodeIndexer,
    IndexedSymbol,
    _is_security_sensitive,
    detect_language,
)


class TestDetectLanguage:
    def test_python(self):
        assert detect_language("app.py") == "python"

    def test_javascript(self):
        assert detect_language("app.js") == "javascript"

    def test_typescript(self):
        assert detect_language("app.ts") == "typescript"

    def test_tsx(self):
        assert detect_language("App.tsx") == "typescript"

    def test_java(self):
        assert detect_language("Main.java") == "java"

    def test_go(self):
        assert detect_language("main.go") == "go"

    def test_rust(self):
        assert detect_language("main.rs") == "rust"

    def test_markdown(self):
        assert detect_language("README.md") == "markdown"

    def test_unsupported(self):
        assert detect_language("config.xyz") is None

    def test_no_extension(self):
        assert detect_language("Makefile") is None


class TestSecuritySensitiveDetection:
    def test_auth_function(self):
        assert _is_security_sensitive("authenticate", "def authenticate(user, password)")

    def test_password_function(self):
        assert _is_security_sensitive("check_password")

    def test_token_function(self):
        assert _is_security_sensitive("create_token")

    def test_sql_query(self):
        assert _is_security_sensitive("execute_query", "def execute_query(sql)")

    def test_encrypt_function(self):
        assert _is_security_sensitive("encrypt_data")

    def test_innocent_function(self):
        assert not _is_security_sensitive("format_date")

    def test_innocent_class(self):
        assert not _is_security_sensitive("UserFormatter", "class UserFormatter")

    def test_file_handler(self):
        assert _is_security_sensitive("open_file")


class TestCodeIndexer:
    async def test_index_python_file(self, sample_python_code):
        """Test that indexing a Python file extracts symbols."""
        indexer = CodeIndexer()
        # Create a minimal mock mirror
        from unittest.mock import AsyncMock
        mirror = AsyncMock()
        mirror.url = ""

        result = await indexer.index_file("app.py", sample_python_code, mirror)

        assert result.path == "app.py"
        assert result.language == "python"
        assert result.is_supported
        assert len(result.symbols) > 0

        # Check we found the class
        class_symbols = [s for s in result.symbols if s.symbol_type.value == "class"]
        assert len(class_symbols) >= 1
        assert class_symbols[0].name == "UserService"

        # Check we found functions
        func_symbols = [s for s in result.symbols if s.symbol_type.value == "function"]
        func_names = [s.name for s in func_symbols]
        assert "create_token" in func_names
        assert "validate_input" in func_names

        # Check we found methods
        method_symbols = [s for s in result.symbols if s.symbol_type.value == "method"]
        method_names = [s.name for s in method_symbols]
        assert "get_user" in method_names
        assert "authenticate" in method_names

    async def test_index_javascript_file(self, sample_javascript_code):
        """Test that indexing a JavaScript file extracts symbols."""
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()

        result = await indexer.index_file("server.js", sample_javascript_code, mirror)

        assert result.path == "server.js"
        assert result.language == "javascript"
        assert result.is_supported

    async def test_index_unsupported_file(self):
        """Test that unsupported files are handled gracefully."""
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()

        result = await indexer.index_file("config.xyz", "some content", mirror)

        assert result.path == "config.xyz"
        assert result.language is None
        assert not result.is_supported

    async def test_index_extracts_relationships(self, sample_python_code):
        """Test that indexing extracts import/call relationships."""
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()

        result = await indexer.index_file("app.py", sample_python_code, mirror)

        # Should have some relationships (imports or calls)
        assert len(result.relationships) > 0

        # Check for import relationships
        import_rels = [r for r in result.relationships if r.relation_type.value == "imports"]
        assert len(import_rels) > 0

    async def test_content_hash_is_computed(self, sample_python_code):
        """Test that content hash is computed for files."""
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()

        result = await indexer.index_file("app.py", sample_python_code, mirror)

        assert len(result.content_hash) == 64  # SHA-256 hex

    async def test_security_sensitive_symbols_detected(self, sample_python_code):
        """Test that security-sensitive symbols are identified."""
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()

        result = await indexer.index_file("app.py", sample_python_code, mirror)

        sensitive = indexer.get_security_sensitive_symbols(result.symbols)
        sensitive_names = [s.name for s in sensitive]
        assert "authenticate" in sensitive_names
        assert "create_token" in sensitive_names
        assert "validate_input" in sensitive_names

    async def test_tsx_file_uses_tsx_grammar(self):
        from unittest.mock import AsyncMock

        indexer = CodeIndexer()
        source = (
            "export function App() {\n"
            "  return <main><span>Hello</span></main>;\n"
            "}\n"
        )

        result = await indexer.index_file("App.tsx", source, AsyncMock())

        assert result.is_supported
        assert result.errors == []
        assert any(
            symbol.name == "App" and symbol.symbol_type.value == "function"
            for symbol in result.symbols
        )

    async def test_cpp_dialect_parse_recovery_is_nonfatal(self):
        from unittest.mock import AsyncMock

        result = await CodeIndexer().index_file(
            "kernel.cpp",
            "void ordinary() {}\n"
            "__global__ void kernel() { launch<<<1, 1>>>(); }\n",
            AsyncMock(),
        )

        assert result.is_supported
        assert result.errors == []
        assert result.warnings
        assert result.symbols

    async def test_parser_recovery_keeps_file_and_extracts_best_effort_symbols(self):
        from unittest.mock import AsyncMock

        indexer = CodeIndexer()
        result = await indexer.index_file(
            "broken.py",
            "def valid_function():\n    return 1\n\ndef broken(:\n    return 2\n",
            AsyncMock(),
        )

        assert result.is_supported
        assert result.errors == []
        assert result.warnings
        assert any(symbol.name == "valid_function" for symbol in result.symbols)

    async def test_repository_index_aggregates_parser_recovery_warnings(self):
        from unittest.mock import AsyncMock

        mirror = AsyncMock()
        mirror.get_file_content.return_value = "def broken(:\n    return 1\n"
        indexer = CodeIndexer()

        result = await indexer.index_repository(
            mirror,
            "a" * 40,
            file_paths=["broken.py", "other.py"],
        )

        assert len(result.files) == 2
        assert all(file.errors == [] for file in result.files)
        assert all(file.warnings for file in result.files)
        assert result.errors == []
        assert len(result.warnings) == 1
        assert "2 file(s)" in result.warnings[0]
        assert result.unsupported == []
        assert result.total_symbols > 0
        assert result.total_relationships == 0

    async def test_index_csharp_file_extracts_symbols(self, sample_csharp_code):
        """Test that C# files extract classes, methods, interfaces, and properties.
        
        This is a regression test for a past issue where C# parser initialization
        failed silently, returning 0 symbols from valid C# files.
        """
        indexer = CodeIndexer()
        from unittest.mock import AsyncMock
        mirror = AsyncMock()
        mirror.url = ""

        result = await indexer.index_file("UserManager.cs", sample_csharp_code, mirror)

        assert result.path == "UserManager.cs"
        assert result.language == "csharp"
        assert result.is_supported, f"C# should be supported. Errors: {result.errors}"
        assert len(result.symbols) > 0, "C# file should extract symbols"

        # Check we found the namespace
        namespace_symbols = [s for s in result.symbols if s.symbol_type.value == "module"]
        assert any(s.name == "UserService" for s in namespace_symbols), "Should find namespace"

        # Check we found the class
        class_symbols = [s for s in result.symbols if s.symbol_type.value == "class"]
        class_names = [s.name for s in class_symbols]
        assert "UserManager" in class_names, f"Should find UserManager class. Got: {class_names}"
        assert "User" in class_names, f"Should find User class. Got: {class_names}"

        # Check we found the interface
        interface_symbols = [s for s in result.symbols if s.symbol_type.value == "interface"]
        interface_names = [s.name for s in interface_symbols]
        assert "IUserRepository" in interface_names, f"Should find IUserRepository interface. Got: {interface_names}"

        # Check we found methods
        method_symbols = [s for s in result.symbols if s.symbol_type.value == "method"]
        method_names = [s.name for s in method_symbols]
        assert "Authenticate" in method_names, f"Should find Authenticate method. Got: {method_names}"
        assert "CreateToken" in method_names, f"Should find CreateToken method. Got: {method_names}"
        assert "VerifyPassword" in method_names, f"Should find VerifyPassword method. Got: {method_names}"

    async def test_csharp_parser_available(self):
        """Test that C# parser is available and can be initialized."""
        from prism.core.indexer import is_parser_available
        
        # This test verifies that the C# parser initialization fix is working
        result = is_parser_available("csharp")
        assert result is not False, "C# parser should be available (not explicitly fail)"
