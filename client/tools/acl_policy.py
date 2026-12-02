"""CLI оценки снимка ACL; общая policy используется и ConfigStore."""
from client.app.windows_acl_policy import *  # сохранён совместимый инструмент

if __name__ == '__main__':
    import sys
    sys.exit(main())
