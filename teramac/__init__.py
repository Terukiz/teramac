import warnings

__version__ = "1.0.0"
APP_NAME = "TeraMac"

# The cryptography package warns about DSA keys every time asyncssh is imported.
warnings.filterwarnings("ignore", message=".*DSA is deprecated.*")
