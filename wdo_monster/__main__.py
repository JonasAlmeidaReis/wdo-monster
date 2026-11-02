import argparse
import logging


def main():
    parser = argparse.ArgumentParser(description="WDO Monster — somente conta demo")
    parser.add_argument("command", choices=["backend", "desktop", "migrate"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from .config import Environment

    env = Environment()
    if args.command == "backend":
        import uvicorn
        from .api import create_app

        uvicorn.run(create_app(env), host="127.0.0.1", port=env.port)
    elif args.command == "migrate":
        from .db import Store

        store = Store(env.database_url.get_secret_value())
        try:
            store.migrate()
            store.seed()
            print("Banco atualizado; sete estratégias otimizadas do catálogo inicial cadastradas.")
        finally:
            store.close()
    else:
        from .desktop import launch

        launch(env)


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    main()
