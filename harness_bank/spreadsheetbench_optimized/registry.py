import importlib.util
import sys
from pathlib import Path
BANK_ROOT = Path(__file__).resolve().parent
PACKAGE = 'fahr_capability_94254bdad7208a018786'
if PACKAGE not in sys.modules:
    spec = importlib.util.spec_from_file_location(PACKAGE, BANK_ROOT / '__init__.py', submodule_search_locations=[str(BANK_ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
TOOL_FACTORIES = {}
MIDDLEWARE_FACTORIES = {'prefilled_guard': 'fahr_capability_94254bdad7208a018786.middlewares.prefilled_guard:make_middleware', 'empty_turn_guard': 'fahr_capability_94254bdad7208a018786.middlewares.empty_turn_guard:make_middleware', 'output_guard': 'fahr_capability_94254bdad7208a018786.middlewares.output_guard:make_middleware', 'turn_budget': 'fahr_capability_94254bdad7208a018786.middlewares.turn_budget:make_middleware', 'answer_range_guard': 'fahr_capability_94254bdad7208a018786.middlewares.answer_range_guard:make_middleware'}
