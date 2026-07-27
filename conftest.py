# Пустой conftest.py в корне репозитория — гарантирует, что pytest добавляет
# корень проекта в sys.path, и tests/test_sort.py может делать `import sort`
# (sort.py лежит в корне, а не в пакете).
