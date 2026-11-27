import asyncio
import os
import asyncpg

async def main():
    dsn = os.environ["DATABASE_URL"]
    conn = await asyncpg.connect(dsn)
    try:
        print("Truncating stock_fundamentals...")
        await conn.execute("TRUNCATE TABLE stock_fundamentals CASCADE")
        print("Truncated successfully!")
    finally:
        await conn.close()

if __name__ == "__main__":
    asyncio.run(main())
