import os
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
from dotenv import load_dotenv

# Load env variables from .env
load_dotenv()

def create_database():
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        print("DATABASE_URL not found in environment.")
        return

    # Parse database connection details from connection string
    # Format: postgresql://username:password@localhost:5432/aether
    try:
        # Strip scheme
        url_part = db_url.split("://")[1]
        
        # Split user/pass from host/port/db
        auth_part, host_part = url_part.split("@")
        username, password = auth_part.split(":")
        
        # Split host/port from database name
        host_port, db_name = host_part.split("/")
        if ":" in host_port:
            host, port = host_port.split(":")
        else:
            host = host_port
            port = "5432"
            
        print(f"Connecting to PostgreSQL server at {host}:{port} as user '{username}'...")
        
        # Connect to default 'postgres' database to check and create 'aether' database
        conn = psycopg2.connect(
            dbname="postgres",
            user=username,
            password=password,
            host=host,
            port=port
        )
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        
        cursor = conn.cursor()
        
        # Check if database exists
        cursor.execute(f"SELECT 1 FROM pg_catalog.pg_database WHERE datname = '{db_name}';")
        exists = cursor.fetchone()
        
        if not exists:
            print(f"Database '{db_name}' does not exist. Creating...")
            cursor.execute(f"CREATE DATABASE {db_name};")
            print(f"Database '{db_name}' created successfully.")
        else:
            print(f"Database '{db_name}' already exists.")
            
        cursor.close()
        conn.close()
        
    except Exception as e:
        print(f"Error checking or creating database: {e}")
        print("Please verify your PostgreSQL credentials in the .env file.")

if __name__ == "__main__":
    create_database()
