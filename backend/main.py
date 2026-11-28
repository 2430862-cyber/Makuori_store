
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text
from jose import JWTError, jwt

import models
from database import engine, SessionLocal
from auth import (
    hash_password,
    verify_password,
    create_access_token,
    SECRET_KEY,
    ALGORITHM
)


# =========================
# DATABASE INITIALIZATION
# =========================

# Create tables that do not already exist
models.Base.metadata.create_all(bind=engine)

# Add is_active column to an existing users table
# This prevents errors with databases created before this feature
with engine.begin() as connection:
    user_columns = [
        row[1]
        for row in connection.execute(
            text("PRAGMA table_info(users)")
        )
    ]

    if "is_active" not in user_columns:
        connection.execute(
            text(
                "ALTER TABLE users ADD COLUMN "
                "is_active BOOLEAN NOT NULL DEFAULT 1"
            )
        )


# =========================
# FASTAPI APPLICATION
# =========================

app = FastAPI(title="Makuori Store API")

security = HTTPBearer()


# =========================
# CORS CONFIGURATION
# =========================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "https://makuori-store.vercel.app",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =========================
# PYDANTIC SCHEMAS
# =========================

class ProductSchema(BaseModel):
    name: str
    price: float
    description: str


class UserRegisterSchema(BaseModel):
    name: str
    email: str
    password: str


class UserLoginSchema(BaseModel):
    email: str
    password: str


# =========================
# DATABASE CONNECTION
# =========================

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# =========================
# ACTIVITY LOG HELPER
# =========================

def log_activity(
    db,
    action,
    actor_user_id=None,
    details=None
):
    log = models.ActivityLogModel(
        actor_user_id=actor_user_id,
        action=action,
        details=details
    )

    db.add(log)
    db.commit()


# =========================
# AUTHENTICATION
# =========================

def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"}
    )

    try:
        token = credentials.credentials

        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM]
        )

        user_id = payload.get("sub")

        if user_id is None:
            raise credentials_exception

        user = db.query(models.UserModel).filter(
            models.UserModel.id == int(user_id)
        ).first()

        if user is None:
            raise credentials_exception

        # Reject banned users
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your account has been banned"
            )

        return user

    except (JWTError, ValueError):
        raise credentials_exception


# =========================
# ADMIN AUTHORIZATION
# =========================

def require_admin(
    current_user: models.UserModel = Depends(get_current_user)
):
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required"
        )

    return current_user


# =========================
# HOME
# =========================

@app.get("/")
def home():
    return {"message": "Welcome to Makuori Store API"}


# =========================
# USER REGISTRATION
# =========================

@app.post("/register")
def register_user(
    user: UserRegisterSchema,
    db: Session = Depends(get_db)
):
    existing_user = db.query(models.UserModel).filter(
        models.UserModel.email == user.email
    ).first()

    if existing_user:
        raise HTTPException(
            status_code=400,
            detail="Email already registered"
        )

    hashed_password = hash_password(user.password)

    new_user = models.UserModel(
        name=user.name,
        email=user.email,
        hashed_password=hashed_password,
        role="customer",
        is_active=True
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    log_activity(
        db,
        "USER_REGISTERED",
        new_user.id,
        "New customer registered"
    )

    return {
        "message": "User registered successfully",
        "user_id": new_user.id,
        "name": new_user.name,
        "email": new_user.email,
        "role": new_user.role
    }


# =========================
# USER LOGIN
# =========================

@app.post("/login")
def login_user(
    user: UserLoginSchema,
    db: Session = Depends(get_db)
):
    existing_user = db.query(models.UserModel).filter(
        models.UserModel.email == user.email
    ).first()

    if not existing_user or not verify_password(
        user.password,
        existing_user.hashed_password
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password"
        )

    # Reject banned users from logging in
    if not existing_user.is_active:
        raise HTTPException(
            status_code=403,
            detail="Your account has been banned"
        )

    access_token = create_access_token(
        data={
            "sub": str(existing_user.id),
            "role": existing_user.role
        }
    )

    log_activity(
        db,
        "USER_LOGIN",
        existing_user.id,
        "User logged in"
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": existing_user.id,
            "name": existing_user.name,
            "email": existing_user.email,
            "role": existing_user.role
        }
    }


# =========================
# ADMIN: VIEW ALL USERS
# =========================

@app.get("/admin/users")
def get_all_users(
    db: Session = Depends(get_db),
    current_admin: models.UserModel = Depends(require_admin)
):
    users = db.query(models.UserModel).all()

    return [
        {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "is_active": user.is_active
        }
        for user in users
    ]


# =========================
# ADMIN: BAN USER
# =========================

@app.put("/admin/users/{user_id}/ban")
def ban_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin: models.UserModel = Depends(require_admin)
):
    user = db.query(models.UserModel).filter(
        models.UserModel.id == user_id
    ).first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found"
        )

    if user.id == current_admin.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot ban your own account"
        )

    if user.role == "admin":
        raise HTTPException(
            status_code=400,
            detail="Admin accounts cannot be banned through this endpoint"
        )

    user.is_active = False
    db.commit()

    log_activity(
        db,
        "USER_BANNED",
        current_admin.id,
        f"Admin banned user ID {user.id}"
    )

    return {"message": "User banned successfully"}


# =========================
# ADMIN: UNBAN USER
# =========================

@app.put("/admin/users/{user_id}/unban")
def unban_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin: models.UserModel = Depends(require_admin)
):
    user = db.query(models.UserModel).filter(
        models.UserModel.id == user_id
    ).first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found"
        )

    if user.role == "admin":
        raise HTTPException(
            status_code=400,
            detail="Admin accounts cannot be unbanned through this endpoint"
        )

    user.is_active = True
    db.commit()

    log_activity(
        db,
        "USER_UNBANNED",
        current_admin.id,
        f"Admin unbanned user ID {user.id}"
    )

    return {"message": "User unbanned successfully"}


# =========================
# ADMIN: VIEW ACTIVITY LOGS
# =========================

@app.get("/admin/activity-logs")
def get_activity_logs(
    db: Session = Depends(get_db),
    current_admin: models.UserModel = Depends(require_admin)
):
    logs = db.query(models.ActivityLogModel).order_by(
        models.ActivityLogModel.created_at.desc()
    ).all()

    return [
        {
            "id": log.id,
            "actor_user_id": log.actor_user_id,
            "action": log.action,
            "details": log.details,
            "created_at": log.created_at
        }
        for log in logs
    ]


# =========================
# PRODUCT OPERATIONS
# =========================

# CREATE PRODUCT (ADMIN ONLY)
@app.post("/products")
def create_product(
    product: ProductSchema,
    db: Session = Depends(get_db),
    current_user: models.UserModel = Depends(require_admin)
):
    new_product = models.ProductModel(**product.model_dump())

    db.add(new_product)
    db.commit()
    db.refresh(new_product)

    log_activity(
        db,
        "PRODUCT_CREATED",
        current_user.id,
        f"Created product ID {new_product.id}"
    )

    return new_product


# READ ALL PRODUCTS (PUBLIC)
@app.get("/products")
def get_products(db: Session = Depends(get_db)):
    return db.query(models.ProductModel).all()


# READ ONE PRODUCT (PUBLIC)
@app.get("/products/{product_id}")
def get_product(
    product_id: int,
    db: Session = Depends(get_db)
):
    product = db.query(models.ProductModel).filter(
        models.ProductModel.id == product_id
    ).first()

    if not product:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    return product


# UPDATE PRODUCT (ADMIN ONLY)
@app.put("/products/{product_id}")
def update_product(
    product_id: int,
    updated_product: ProductSchema,
    db: Session = Depends(get_db),
    current_user: models.UserModel = Depends(require_admin)
):
    product = db.query(models.ProductModel).filter(
        models.ProductModel.id == product_id
    ).first()

    if not product:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    product.name = updated_product.name
    product.price = updated_product.price
    product.description = updated_product.description

    db.commit()
    db.refresh(product)

    log_activity(
        db,
        "PRODUCT_UPDATED",
        current_user.id,
        f"Updated product ID {product.id}"
    )

    return product


# DELETE PRODUCT (ADMIN ONLY)
@app.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    current_user: models.UserModel = Depends(require_admin)
):
    product = db.query(models.ProductModel).filter(
        models.ProductModel.id == product_id
    ).first()

    if not product:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    db.delete(product)
    db.commit()

    log_activity(
        db,
        "PRODUCT_DELETED",
        current_user.id,
        f"Deleted product ID {product_id}"
    )

    return {"message": "Product deleted successfully"}
