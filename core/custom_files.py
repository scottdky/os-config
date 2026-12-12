#!/usr/bin/env python3
"""Manage injection of custom configuration files into the system.

Allows providing raw configuration files dynamically from config.yaml directly
into the image. Bypasses standard CLI required_configs logic.

Usage: Configure the 'custom_files.files' list in config.yaml.
"""
import sys
from pathlib import Path

# Ensure project root is in sys.path
sys.path.append(str(Path(__file__).resolve().parents[1])) # PROJECT_ROOT

from lib.file_operations import FileListOperation
from lib.operations import OperationPipeline


class CustomFilesOperation(FileListOperation):
    FILES = 'files'
    REQUIRED_CONFIGS = {}

    def __init__(self) -> None:
        super().__init__(moduleName='custom_files', name=self.FILES)


if __name__ == '__main__':
    pipeline = OperationPipeline([CustomFilesOperation()])
    pipeline.run_cli('Inject custom configuration files')
