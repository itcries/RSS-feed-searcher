"""ContentFetch: local article finder & saver."""

import warnings

# urllib3 (pulled in by trafilatura) warns about optional SOCKS support; irrelevant here.
warnings.filterwarnings("ignore", message=".*SOCKS support.*")

__version__ = "0.1.0"
