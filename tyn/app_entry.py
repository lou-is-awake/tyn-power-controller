"""HA App entrypoint; fake and inert modes remain explicit offline tools."""
import sys
from native import main as offline_main

if __name__ == '__main__':
    if sys.argv[1:] == ['--inert']:
        offline_main()
    elif sys.argv[1:] in (['--fake'],['--fake-ui']):
        offline_main()
    elif not sys.argv[1:]:
        from ha_app import main
        main()
    else:
        raise SystemExit('supported: default HA App, --inert, --fake, --fake-ui')
