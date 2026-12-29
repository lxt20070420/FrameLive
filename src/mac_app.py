"""Apple Silicon entry point. All panel behaviour lives in app.Panel."""
import sys

if __name__=='__main__':
    from app import main
    sys.exit(main())
