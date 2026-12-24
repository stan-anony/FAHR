import importlib.util
import sys
from pathlib import Path
BANK_ROOT = Path(__file__).resolve().parent
PACKAGE = 'fahr_capability_e76c7d2c7b599b6a405c'
if PACKAGE not in sys.modules:
    spec = importlib.util.spec_from_file_location(PACKAGE, BANK_ROOT / '__init__.py', submodule_search_locations=[str(BANK_ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
TOOL_FACTORIES = {}
MIDDLEWARE_FACTORIES = {'failure_recovery_instruction': 'fahr_capability_e76c7d2c7b599b6a405c.middlewares.failure_recovery_instruction:make_middleware', 'context_guard': 'fahr_capability_e76c7d2c7b599b6a405c.middlewares.context_guard:make_middleware', 'bootstrap_instruction': 'fahr_capability_e76c7d2c7b599b6a405c.middlewares.bootstrap_instruction:make_middleware', 'submit_gate': 'fahr_capability_e76c7d2c7b599b6a405c.middlewares.submit_gate:make_middleware'}
