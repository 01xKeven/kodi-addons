# Module: default
# Author: jurialmunkey
# License: GPL v.3 https://www.gnu.org/copyleft/gpl.html
if __name__ == '__main__':
    import os
    import sys
    if sys.platform == 'win32':
        import platform
        if getattr(platform, '_uname_cache', None) is None:
            try:
                _wv = sys.getwindowsversion()
                platform._uname_cache = platform.uname_result(
                    'Windows',
                    os.environ.get('COMPUTERNAME', ''),
                    str(_wv.major),
                    f'{_wv.major}.{_wv.minor}.{_wv.build}',
                    os.environ.get('PROCESSOR_ARCHITECTURE', 'AMD64'),
                )
            except Exception:
                pass
    from tmdbhelper.lib.items.router import Router
    Router(int(sys.argv[1]), sys.argv[2][1:]).run()
