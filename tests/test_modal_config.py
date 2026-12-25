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

    def test_gpu_image_huggingface_versions_resolve_together(self):
        source = Path(__file__).parents[1] / "modal_worker" / "wan_engine.py"
        module = ast.parse(source.read_text())
        pinned = {
            node.value
            for node in ast.walk(module)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertIn("diffusers==0.40.0", pinned)
        self.assertIn("transformers==5.24.1", pinned)
        self.assertIn("huggingface_hub==1.33.0", pinned)
        self.assertIn("tokenizers==0.23.3", pinned)
        self.assertIn("safetensors==0.8.0", pinned)
        self.assertNotIn("huggingface_hub==0.36.0", pinned)
        self.assertNotIn("transformers==4.57.1", pinned)

    def test_http_routes_do_not_defer_fastapi_request_annotation(self):
        source = Path(__file__).parents[1] / "modal_worker" / "wan_engine.py"
        module = ast.parse(source.read_text())
        future_annotations = [
            node
            for node in module.body
            if isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ]
        self.assertEqual(future_annotations, [])


if __name__ == "__main__":
    unittest.main()
