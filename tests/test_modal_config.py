import ast
import unittest
from pathlib import Path


class ModalConfigTests(unittest.TestCase):
    def test_http_web_function_does_not_configure_retries(self):
        source = Path(__file__).parents[1] / "modal_worker" / "wan_engine.py"
        module = ast.parse(source.read_text())
        http_app = next(
            node
            for node in module.body
            if isinstance(node, ast.FunctionDef) and node.name == "modal_http_app"
        )
        function_decorator = next(
            decorator
            for decorator in http_app.decorator_list
            if isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "function"
        )

        self.assertNotIn("retries", {keyword.arg for keyword in function_decorator.keywords})


if __name__ == "__main__":
    unittest.main()
