import importlib.util
import sys
from pathlib import Path
BANK_ROOT = Path(__file__).resolve().parent
PACKAGE = 'fahr_capability_653c6428a6f3f1625e32'
if PACKAGE not in sys.modules:
    spec = importlib.util.spec_from_file_location(PACKAGE, BANK_ROOT / '__init__.py', submodule_search_locations=[str(BANK_ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
TOOL_FACTORIES = {'propose_retrosynthesis': 'fahr_capability_653c6428a6f3f1625e32.tools.propose_retrosynthesis:make_tool', 'smiles_check': 'fahr_capability_653c6428a6f3f1625e32.tools.smiles_check:make_tool', 'verify_answer': 'fahr_capability_653c6428a6f3f1625e32.tools.verify_answer:make_tool'}
MIDDLEWARE_FACTORIES = {'completeness_guard': 'fahr_capability_653c6428a6f3f1625e32.middlewares.completeness_guard:make_middleware', 'answer_guard': 'fahr_capability_653c6428a6f3f1625e32.middlewares.answer_guard:make_middleware'}
