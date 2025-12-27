import os
import asyncio
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, BackgroundTasks
from pydantic import BaseModel
import httpx
from twilio.rest import Client

# Constants
LOW_THRESHOLD = 40.0
HIGH_THRESHOLD = 70.0

# Pydantic Models
class Contact(BaseModel):
    phone: str
    email: str
    whatsapp: Optional[str] = None

class Metadata(BaseModel):
    device_id: str
    ip: str
    timestamp: str
    reason_codes: List[str] = []
    extra: Dict[str, Any] = {}

class DecisionRequest(BaseModel):
    transaction_id: str
    merchant_id: str
    amount: float
    risk_score: float
    customer_contact: Contact
    merchant_contact: Contact
    metadata: Metadata

class DecisionResponse(BaseModel):
    transaction_id: str
    action: str
    challenge_type: Optional[str]
    message: str
    reason_codes: List[str]
    channel: str
    psp_blocked: bool = False

# FastAPI App
app = FastAPI(title="GuardianAI Alert & Block Agent", version="1.0.0")

def evaluate_decision(risk_score: float, amount: float) -> tuple[str, Optional[str], str, str]:
    """Decision logic: ALLOW < 40, REVIEW 40-70, BLOCK >= 70"""
    # Determine channel based on amount
    if amount < 10000:
        channel = "UPI"
    elif amount < 100000:
        channel = "CARD"
    else:
        channel = "NET_BANKING"
    
    if risk_score < LOW_THRESHOLD:
        return "ALLOW", None, "Low risk transaction allowed", channel
    elif risk_score < HIGH_THRESHOLD:
        return "REVIEW", "MANUAL", "Transaction requires manual review. Do you want to proceed?", channel
    else:
        return "BLOCK", None, "High risk transaction blocked", channel

async def send_twilio_alert(request: DecisionRequest):
    """Send Twilio SMS alert for blocked transactions"""
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    from_phone = os.getenv("TWILIO_PHONE_NUMBER")
    
    if not all([account_sid, auth_token, from_phone]):
        return
    
    try:
        client = Client(account_sid, auth_token)
        message_body = f"ALERT: Transaction {request.transaction_id} blocked. Amount: {request.amount}. Risk Score: {request.risk_score}"
        
        # Send to merchant
        client.messages.create(
            body=message_body,
            from_=from_phone,
            to=request.merchant_contact.phone
        )
    except Exception:
        pass

async def block_psp_transaction(transaction_id: str):
    """Block PSP transaction by calling sandbox API"""
    psp_block_url = os.getenv("PSP_BLOCK_URL")
    if not psp_block_url:
        return False
    
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.post(
                psp_block_url,
                json={"transaction_id": transaction_id, "action": "BLOCK"}
            )
            return response.status_code == 200
    except Exception:
        return False

async def log_decision(request: DecisionRequest, response: DecisionResponse):
    """Log decision to external service"""
    logging_url = os.getenv("LOGGING_SERVICE_URL")
    if not logging_url:
        return
    
    payload = {
        "transaction_id": request.transaction_id,
        "merchant_id": request.merchant_id,
        "amount": request.amount,
        "risk_score": request.risk_score,
        "channel": response.channel,
        "action": response.action,
        "challenge_type": response.challenge_type,
        "timestamp": request.metadata.timestamp,
        "reason_codes": request.metadata.reason_codes,
        "psp_blocked": response.psp_blocked
    }
    
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            await client.post(logging_url, json=payload)
    except Exception:
        pass

@app.post("/decision", response_model=DecisionResponse)
async def make_decision(request: DecisionRequest, background_tasks: BackgroundTasks):
    """Main decision endpoint"""
    # Synchronous decision logic
    action, challenge_type, message, channel = evaluate_decision(request.risk_score, request.amount)
    
    # For BLOCK actions, attempt PSP blocking synchronously
    psp_blocked = False
    if action == "BLOCK":
        psp_blocked = await block_psp_transaction(request.transaction_id)
    
    response = DecisionResponse(
        transaction_id=request.transaction_id,
        action=action,
        challenge_type=challenge_type,
        message=message,
        reason_codes=request.metadata.reason_codes,
        channel=channel,
        psp_blocked=psp_blocked
    )
    
    # Schedule background tasks (non-blocking)
    if action == "BLOCK":
        background_tasks.add_task(send_twilio_alert, request)
    background_tasks.add_task(log_decision, request, response)
    
    return response

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy"}

# Environment variables needed:
# TWILIO_ACCOUNT_SID=your_account_sid
# TWILIO_AUTH_TOKEN=your_auth_token  
# TWILIO_PHONE_NUMBER=+1234567890
# PSP_BLOCK_URL=http://your-teammate-sandbox-url/block
# LOGGING_SERVICE_URL=http://your-logging-service/log

# Example curl command:
# curl -X POST "http://localhost:8001/decision" \
#   -H "Content-Type: application/json" \
#   -d '{
#     "transaction_id": "tx_123",
#     "merchant_id": "merchant_456",
#     "amount": 100000,
#     "risk_score": 90,
#     "customer_contact": {
#       "phone": "+91XXXXXXXXXX",
#       "email": "user@example.com"
#     },
#     "merchant_contact": {
#       "phone": "+91YYYYYYYYYY",
#       "email": "merchant@example.com"
#     },
#     "metadata": {
#       "device_id": "device123",
#       "ip": "1.2.3.4",
#       "timestamp": "2025-12-27T10:00:00Z",
#       "reason_codes": [],
#       "extra": {}
#     }
#   }'