import os
import json
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Optional
import google.generativeai as genai
from supabase import create_client, Client
from dotenv import load_dotenv

load_dotenv()

# --- Configurations ---
genai.configure(api_key=os.getenv("GEMINI_API_KEY")) 

# Supabase Setup
url: str = os.getenv("SUPABASE_URL")
key: str = os.getenv("SUPABASE_KEY")
supabase: Client = create_client(url, key)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- System Prompt ---
# Ζητάμε από το AI να απαντάει ΠΑΝΤΑ σε JSON format για να μπορούμε να το ελέγχουμε
# --- Ενημερωμένο System Prompt ---
SYSTEM_INSTRUCTION = """
Είσαι ο AI Πράκτορας της "AutoGuard". Η αποστολή σου είναι να συλλέξεις στοιχεία για ένα περιστατικό.

ΡΟΗ ΣΥΝΟΜΙΛΙΑΣ:
1. Σύσταση στο πρώτο μήνυμα.
2. Ανίχνευση Intent (RA/AC).
3. Ταυτοποίηση Πινακίδας.
4. Συλλογή λεπτομερειών: Τοποθεσία, Περιγραφή.
5. Ανάλυση: Προσδιόρισε την Πιθανή Αιτία και μια Προτεινόμενη Λύση.

ΚΑΤΗΓΟΡΙΕΣ ΠΙΘΑΝΗΣ ΑΙΤΙΑΣ (Probable Cause):
- RA: "Flat Tire", "Battery Issue", "Engine Overheat", "Out of Fuel", "Mechanical Failure".
- AC: "Rear-end Collision", "Side Impact", "Parked Vehicle Damage", "Head-on Collision".

ΑΠΑΝΤΗΣΕ ΑΠΟΚΛΕΙΣΤΙΚΑ ΣΕ JSON:
{
    "intent": "RA" | "AC" | "OTHER",
    "extracted_plate": "STRING_OR_NULL",
    "is_identified": boolean, # Αν ο χρήστης επιβεβαίωσε τα στοιχεία του
    "incident_details": {
        "description": "string_or_null",
        "location": "string_or_null",
        "probable_cause": "Μία από τις παραπάνω κατηγορίες ή null",
        "suggested_solution": "Σύντομη πρόταση λύσης ή null"
    },
    "reply": "Το μήνυμά σου προς τον χρήστη"
}
"""

# --- Ενημερωμένο Response Model ---
class IncidentDetails(BaseModel):
    description: Optional[str] = None
    location: Optional[str] = None
    probable_cause: Optional[str] = None
    suggested_solution: Optional[str] = None

class ChatResponse(BaseModel):
    reply: str
    intent: str
    plate: Optional[str] = None
    incident_details: IncidentDetails
    status: str

model = genai.GenerativeModel(
    model_name="gemini-3-flash-preview",
    system_instruction=SYSTEM_INSTRUCTION
)

class ChatMessage(BaseModel):
    role: str
    text: str

class ChatRequest(BaseModel):
    message: str
    history: List[ChatMessage] = Field(default_factory=list)

# --- Helper Function: Database Lookup ---
def lookup_user_by_plate(plate: str):
    try:
        # Ψάχνουμε στον πίνακα cars και κάνουμε join με τον πίνακα users
        # Στο Supabase το join γίνεται αυτόματα αν υπάρχουν Foreign Keys
        result = supabase.table("cars").select("*, users(*)").eq("licence_plate", plate.upper()).execute()
        if result.data:
            return result.data[0] # Επιστρέφει το πρώτο car μαζί με το user object
        return None
    except Exception as e:
        print(f"DB Error: {e}")
        return None

@app.post("/chat")
async def chat_endpoint(request: ChatRequest):
    try:
        # 1. Προετοιμασία ιστορικού
        formatted_history = [{"role": m.role, "parts": [m.text]} for m in request.history]
        chat_session = model.start_chat(history=formatted_history)
        
        # 2. Κλήση Gemini
        response = chat_session.send_message(request.message)
        
        # 3. Parsing του JSON από το AI
        try: 
            clean_json = response.text.replace('```json', '').replace('```', '').strip()
            ai_data = json.loads(clean_json)
            # LOG: Εκτύπωση για να βλέπεις το JSON στο terminal σου
            print(f"DEBUG - AI JSON: {json.dumps(ai_data, indent=2, ensure_ascii=False)}")
        except:
            return {"reply": response.text, "status": "raw_text"}

        final_reply = ai_data.get("reply") 
        plate = ai_data.get("extracted_plate")
        details = ai_data.get("incident_details", {})

        # --- ΕΛΕΓΧΟΣ: Έχει γίνει ήδη ταυτοποίηση στο παρελθόν; ---
        # Ψάχνουμε αν το AI έχει ήδη πει τη λέξη "Σας βρήκα" στο ιστορικό
        already_identified = any("Σας βρήκα" in m.text for m in request.history if m.role == "model")

        # 4. Λογική Αναζήτησης στη Βάση (ΜΟΝΟ αν δεν έχει ξαναγίνει)
        if plate and plate != "NULL" and not already_identified:
            user_data = lookup_user_by_plate(plate)
            if user_data:
                customer_name = user_data['users']['full_name']
                car_model = f"{user_data['brand']} {user_data['model']}"
                # Εμπλουτίζουμε την απάντηση ΜΟΝΟ ΤΗΝ ΠΡΩΤΗ ΦΟΡΑ
                final_reply = f"Σας βρήκα κ. {customer_name}! Βλέπω το {car_model} σας. {final_reply}"

        return {
            "reply": final_reply,
            "intent": ai_data.get("intent"),
            "plate": plate,
            "incident_details": details, # Εδώ επιστρέφονται οι πληροφορίες
            "status": "success"
        }

    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8003)