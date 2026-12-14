"""One offline initialization, supervised by the normal commit handshake."""

import sys
from pathlib import Path

from stockfarm.offline import restore
from stockfarm.storage.backends.sqlite import data_directory
from stockfarm.storage.writers.offline import initialize_market
from stockfarm.workers.metadata.download import authorize, progress


def main():
    upload = Path(sys.argv[1])
    extracted = upload.parent / "market"
    progress(1, "校验 SFK 文件、数据库版本和摘要")
    restore(upload, extracted)
    progress(2, "按证券代码映射并写入日线和交易状态")
    initialize_market(
        extracted,
        data_directory(),
        replace=sys.argv[2] == "replace",
        before_commit=lambda: authorize(lambda _, message: progress(3, message)),
    )


if __name__ == "__main__":
    main()
