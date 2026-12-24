from flask import Blueprint

# Annotated: routes imports this name back during the import cycle below, and
# without the annotation mypy cannot infer its type there.
academic_bp: Blueprint = Blueprint("academic", __name__, template_folder="templates")

from app.modules.academic import routes  # noqa: E402, F401
from app.modules.academic.routes import _register_tabs, _register_user_panel  # noqa: E402

_register_tabs()
_register_user_panel()
