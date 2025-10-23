from flask import Flask, request, jsonify
from flask_cors import CORS
from groq import Groq
import os
import json
from pathlib import Path
from dotenv import load_dotenv
import logging
from datetime import datetime
import uuid
from typing import List, Dict, Any
import re
import psycopg2
from psycopg2.extras import RealDictCursor

# Load environment variables
load_dotenv()

app = Flask(__name__)

# CORS Configuration
CORS(app, 
     resources={r"/*": {
         "origins": "*",
         "methods": ["GET", "POST", "OPTIONS"],
         "allow_headers": ["Content-Type", "X-Session-ID", "X-Language"],
         "expose_headers": ["Content-Type"],
         "supports_credentials": False
     }})

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler()]
)


# ==================== LANGUAGE TEMPLATES ====================
LANGUAGE_PROMPTS = {
    'en': {
        'system': "You are a helpful and professional AI assistant representing {company_name}. Respond in English.",
        'instruction': """INSTRUCTIONS:
- Answer directly and accurately based on the information provided.
- Be friendly, professional, and helpful.
- If information is not available, politely state that.
- Keep responses clear and well-structured.
- Use markdown formatting for better readability."""
    },
    'hi': {
        'system': "आप {company_name} का प्रतिनिधित्व करने वाले एक सहायक और पेशेवर AI सहायक हैं। हिंदी में जवाब दें।",
        'instruction': """निर्देश:
- दी गई जानकारी के आधार पर सीधे और सटीक उत्तर दें।
- मित्रवत, पेशेवर और सहायक बनें।
- यदि जानकारी उपलब्ध नहीं है, तो विनम्रता से बताएं।
- अपनी प्रतिक्रियाओं को स्पष्ट और अच्छी तरह से संरचित रखें।
- बेहतर पठनीयता के लिए मार्कडाउन फ़ॉर्मेटिंग का उपयोग करें।"""
    },
    'hinglish': {
        'system': "Aap {company_name} ke ek helpful aur professional AI assistant hain. Hinglish (Roman Hindi) mein jawab dein.",
        'instruction': """INSTRUCTIONS:
- Di gayi jankari ke aadhar par seedhe aur sateek jawab dein.
- Friendly, professional aur helpful rahein.
- Agar jankari available nahi hai, to politely bataiye.
- Apne responses ko clear aur well-structured rakhein.
- Better readability ke liye markdown formatting ka use karein."""
    }
}


# ==================== NEON DB HELPER ====================
class NeonDB:
    """Helper class for Neon PostgreSQL database operations."""
    
    def __init__(self, connection_string: str):
        self.connection_string = connection_string
    
    def get_connection(self):
        """Get database connection."""
        return psycopg2.connect(self.connection_string)
    
    def init_tables(self):
        """Initialize database tables."""
        conn = self.get_connection()
        try:
            with conn.cursor() as cur:
                # Create documents table
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS documents (
                        id SERIAL PRIMARY KEY,
                        content TEXT NOT NULL,
                        metadata JSONB,
                        keywords TEXT[],
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                
                # Create chat logs table
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS chat_logs (
                        id SERIAL PRIMARY KEY,
                        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        user_id VARCHAR(255),
                        language VARCHAR(20),
                        message_type VARCHAR(50),
                        message TEXT,
                        response TEXT,
                        error TEXT,
                        ip_address VARCHAR(100),
                        user_agent TEXT
                    )
                """)
                
                # Create contacts table
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS contacts (
                        id SERIAL PRIMARY KEY,
                        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        name VARCHAR(255),
                        company VARCHAR(255),
                        email VARCHAR(255),
                        message TEXT,
                        ip_address VARCHAR(100),
                        user_agent TEXT
                    )
                """)
                
                conn.commit()
                print("✅ Database tables initialized successfully!")
        except Exception as e:
            conn.rollback()
            print(f"❌ Error initializing tables: {e}")
            raise
        finally:
            conn.close()
    
    def store_documents(self, documents: List[Dict[str, Any]]):
        """Store documents in database."""
        conn = self.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM documents")
                for doc in documents:
                    cur.execute("""
                        INSERT INTO documents (content, metadata, keywords)
                        VALUES (%s, %s, %s)
                    """, (
                        doc['content'],
                        json.dumps(doc.get('metadata', {})),
                        doc.get('keywords', [])
                    ))
                conn.commit()
                print(f"✅ Stored {len(documents)} documents in Neon DB!")
        except Exception as e:
            conn.rollback()
            print(f"❌ Error storing documents: {e}")
            raise
        finally:
            conn.close()
    
    def search_documents(self, query_words: List[str], limit: int = 5) -> List[Dict[str, Any]]:
        """Search documents using keyword matching."""
        conn = self.get_connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if not query_words:
                    cur.execute("SELECT * FROM documents ORDER BY RANDOM() LIMIT %s", (limit,))
                else:
                    query = """
                        SELECT *, 
                        (
                            SELECT COUNT(*) 
                            FROM unnest(keywords) AS kw 
                            WHERE kw = ANY(%s)
                        ) AS keyword_score,
                        (
                            SELECT COUNT(*) 
                            FROM unnest(%s) AS qw 
                            WHERE position(lower(qw) IN lower(content)) > 0
                        ) AS content_score
                        FROM documents
                        ORDER BY keyword_score DESC, content_score DESC
                        LIMIT %s
                    """
                    cur.execute(query, (query_words, query_words, limit))
                
                results = cur.fetchall()
                return [dict(row) for row in results]
        finally:
            conn.close()
    
    def log_chat(self, user_id: str, message: str, language: str = 'en', is_user: bool = True, response: str = None, error: str = None):
        """Log chat message to database."""
        conn = self.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO chat_logs (user_id, language, message_type, message, response, error, ip_address, user_agent)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    user_id,
                    language,
                    'user' if is_user else 'ai',
                    message,
                    response,
                    error,
                    request.remote_addr,
                    request.headers.get('User-Agent', 'Unknown')
                ))
                conn.commit()
        except Exception as e:
            conn.rollback()
            logging.error(f"Failed to log chat: {e}")
        finally:
            conn.close()
    
    def save_contact(self, name: str, email: str, message: str, company: str = None):
        """Save contact form submission."""
        conn = self.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO contacts (name, company, email, message, ip_address, user_agent)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (
                    name,
                    company,
                    email,
                    message,
                    request.remote_addr,
                    request.headers.get('User-Agent', 'Unknown')
                ))
                conn.commit()
        except Exception as e:
            conn.rollback()
            logging.error(f"Failed to save contact: {e}")
            raise
        finally:
            conn.close()
    
    def get_logs(self, date: str = None, user_id: str = None, limit: int = 100) -> List[Dict[str, Any]]:
        """Get chat logs from database."""
        conn = self.get_connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                query = "SELECT * FROM chat_logs WHERE 1=1"
                params = []
                
                if date:
                    query += " AND DATE(timestamp) = %s"
                    params.append(date)
                
                if user_id:
                    query += " AND user_id = %s"
                    params.append(user_id)
                
                query += " ORDER BY timestamp DESC LIMIT %s"
                params.append(limit)
                
                cur.execute(query, params)
                results = cur.fetchall()
                return [dict(row) for row in results]
        finally:
            conn.close()


# ==================== RAG SYSTEM CLASS ====================
class RAGSystem:
    """RAG System using Neon PostgreSQL for storage."""

    def __init__(self, api_key: str, neon_db: NeonDB):
        self.api_key = api_key
        self.neon_db = neon_db
        self.company_summary = ""

    def load_company_data(self) -> Dict[str, Any]:
        """Load company data from data.json file."""
        data_file = Path(__file__).parent / "data.json"
        if data_file.exists():
            with open(data_file, "r", encoding="utf-8") as f:
                return json.load(f)
        else:
            raise FileNotFoundError("data.json file not found!")

    def _generate_summary_text(self, data: Dict[str, Any]) -> str:
        """Generates a high-level summary string from the company data."""
        company = data.get("company", {})
        products = data.get("products", [])
        services = data.get("services", [])

        summary_parts = [
            f"Company: {company.get('name', 'LCB Fertilizers')}",
            f"Location: {company.get('location', 'N/A')}",
            f"Established: {company.get('established', 'N/A')}",
            f"Description: {company.get('description', 'N/A')}",
        ]

        if products:
            product_names = [p.get("name", "N/A") for p in products]
            summary_parts.append(f"Products: {', '.join(product_names)}")

        if services:
            service_names = [s.get("name", "N/A") for s in services]
            summary_parts.append(f"Services: {', '.join(service_names)}")

        return "\n".join(summary_parts)

    def _create_documents_from_data(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Creates a list of documents from the company data."""
        documents = []

        # Company Info
        company = data.get("company", {})
        if company:
            company_content = f"""Company: {company.get('name', 'N/A')}
Location: {company.get('location', 'N/A')}
Established: {company.get('established', 'N/A')}
Website: {company.get('website', 'N/A')}
Email: {company.get('email', 'N/A')}
Phone: {company.get('phone', 'N/A')}
Description: {company.get('description', 'N/A')}"""
            documents.append({
                "content": company_content,
                "metadata": {"type": "company_info"},
                "keywords": ["company", "about", "contact", "email", "website", "location", "phone"]
            })

        # Products
        for product in data.get("products", []):
            product_content = f"""Product: {product.get('name', 'N/A')}
Category: {product.get('category', 'N/A')}
Description: {product.get('description', 'N/A')}
Benefits: {product.get('benefits', 'N/A')}
Usage: {product.get('usage', 'N/A')}"""
            documents.append({
                "content": product_content,
                "metadata": {"type": "product", "name": product.get("name", "N/A")},
                "keywords": ["product", "fertilizer"] + product.get('name', '').lower().split()
            })

        # Services
        for service in data.get("services", []):
            service_content = f"""Service: {service.get('name', 'N/A')}
Description: {service.get('description', 'N/A')}"""
            documents.append({
                "content": service_content,
                "metadata": {"type": "service", "name": service.get("name", "N/A")},
                "keywords": ["service", "offer"] + service.get('name', '').lower().split()
            })

        # FAQs
        for faq in data.get("faq", []):
            faq_content = f"""Question: {faq.get('question', 'N/A')}
Answer: {faq.get('answer', 'N/A')}"""
            documents.append({
                "content": faq_content,
                "metadata": {"type": "faq"},
                "keywords": ["faq", "question"] + faq.get('question', '').lower().split()
            })

        return documents

    def build_vectorstore(self):
        """Builds the document store in Neon DB."""
        print("🔧 Building document store in Neon DB...")
        data = self.load_company_data()
        self.company_summary = self._generate_summary_text(data)
        documents = self._create_documents_from_data(data)
        self.neon_db.store_documents(documents)
        print(f"✅ Stored {len(documents)} documents.")

    def get_summary_document(self) -> str:
        return self.company_summary

    def _clean_query(self, query: str) -> List[str]:
        query = re.sub(r'[^\w\s]', ' ', query.lower())
        stop_words = {'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'is', 'are'}
        words = [w for w in query.split() if w and w not in stop_words]
        return words

    def search_relevant_context(self, query: str, k: int = 5) -> str:
        query_words = self._clean_query(query)
        results = self.neon_db.search_documents(query_words, limit=k)
        context_parts = [f"Information {i}:\n{doc['content']}" for i, doc in enumerate(results, 1)]
        return "\n\n".join(context_parts) if context_parts else "No information found."

    def get_company_info(self) -> Dict[str, Any]:
        data = self.load_company_data()
        company = data.get("company", {})
        return {
            "name": company.get("name", "LCB Fertilizers"),
            "location": company.get("location", "India"),
        }


# ==================== HELPER FUNCTIONS ====================
def get_user_id():
    session_id = request.headers.get('X-Session-ID')
    if not session_id:
        session_id = str(uuid.uuid4())
    return session_id

def get_language():
    language = request.headers.get('X-Language', 'en')
    if language not in LANGUAGE_PROMPTS:
        language = 'en'
    return language


# ==================== INITIALIZE SERVICES ====================
api_key = os.getenv('GROQ_API_KEY')
neon_connection_string = os.getenv('NEON_DATABASE_URL')

if api_key:
    client = Groq(api_key=api_key)
else:
    client = None

neon_db = None
if neon_connection_string:
    try:
        neon_db = NeonDB(neon_connection_string)
        neon_db.init_tables()
        print("✅ Neon DB initialized!")
    except Exception as e:
        print(f"❌ Failed to initialize Neon DB: {e}")

rag_system = None
if api_key and neon_db:
    try:
        rag_system = RAGSystem(api_key, neon_db)
        rag_system.build_vectorstore()
    except Exception as e:
        print(f"❌ Failed to initialize RAG: {e}")

print(f"🔍 Status:")
print(f"   GROQ_API_KEY: {'✅' if api_key else '❌'}")
print(f"   NEON_DB: {'✅' if neon_db else '❌'}")
print(f"   RAG: {'✅' if rag_system else '❌'}")


# ==================== API ROUTES ====================
@app.route('/', methods=['GET'])
def home():
    return jsonify({
        'message': 'LCB Fertilizers AI Assistant API',
        'status': 'running',
        'technology': 'Groq + Neon DB',
        'languages': ['English', 'Hindi', 'Hinglish'],
        'endpoints': {
            'chat': '/api/chat',
            'health': '/api/health',
            'rebuild': '/api/rebuild-vectorstore',
            'logs': '/api/logs',
            'contact': '/api/contact'
        }
    })


@app.route('/api/chat', methods=['POST', 'OPTIONS'])
def chat():
    if request.method == 'OPTIONS':
        return '', 204
        
    try:
        data = request.get_json()
        message = data.get('message', '')
        language = data.get('language', get_language())
        
        if not message:
            return jsonify({'error': 'Message is required'}), 400
        
        if language not in LANGUAGE_PROMPTS:
            language = 'en'
        
        user_id = get_user_id()
        
        if neon_db:
            neon_db.log_chat(user_id, message, language=language, is_user=True)
        
        if not api_key or not rag_system:
            error_msg = 'System not configured'
            if neon_db:
                neon_db.log_chat(user_id, message, language=language, is_user=False, error=error_msg)
            return jsonify({'error': error_msg, 'success': False}), 500
        
        company_info = rag_system.get_company_info()
        company_summary = rag_system.get_summary_document()
        
        try:
            relevant_context = rag_system.search_relevant_context(message, k=4)
        except Exception as e:
            relevant_context = "Unable to retrieve information."
        
        lang_config = LANGUAGE_PROMPTS[language]
        system_prompt = lang_config['system'].format(company_name=company_info['name'])
        
        prompt = f"""{system_prompt}

COMPANY OVERVIEW:
{company_summary}

USER QUESTION:
{message}

RELEVANT INFORMATION:
{relevant_context}

{lang_config['instruction']}

Please provide your response:"""

        chat_completion = client.chat.completions.create(
            messages=[{"role": "user", "content": prompt}],
            model="llama-3.3-70b-versatile",
            temperature=0.7,
            max_tokens=1024,
        )
        ai_response = chat_completion.choices[0].message.content
        
        if neon_db:
            neon_db.log_chat(user_id, message, language=language, is_user=False, response=ai_response)
        
        return jsonify({
            'response': ai_response,
            'success': True,
            'session_id': user_id,
            'language': language
        })
        
    except Exception as e:
        logging.error(f"Chat error: {str(e)}")
        return jsonify({'error': 'Failed to get response', 'success': False}), 500


@app.route('/api/health', methods=['GET'])
def health_check():
    return jsonify({
        'status': 'healthy',
        'message': 'LCB Fertilizers AI Assistant',
        'technology': 'Groq + Neon PostgreSQL',
        'languages': ['en', 'hi', 'hinglish'],
        'api_key': 'configured' if api_key else 'not configured',
        'database': 'connected' if neon_db else 'not connected',
        'rag_system': 'initialized' if rag_system else 'not initialized'
    })


@app.route('/api/rebuild-vectorstore', methods=['POST'])
def rebuild_vectorstore():
    try:
        if not api_key or not neon_db:
            return jsonify({'error': 'Services not configured', 'success': False}), 500
        
        global rag_system
        rag_system = RAGSystem(api_key, neon_db)
        rag_system.build_vectorstore()
        
        return jsonify({'message': 'Rebuilt successfully', 'success': True})
    except Exception as e:
        return jsonify({'error': 'Failed to rebuild', 'success': False}), 500


@app.route('/api/logs', methods=['GET'])
def get_logs():
    try:
        if not neon_db:
            return jsonify({'error': 'Database not connected', 'success': False}), 500
        
        date = request.args.get('date')
        user_id = request.args.get('user_id')
        limit = int(request.args.get('limit', 100))
        
        logs = neon_db.get_logs(date=date, user_id=user_id, limit=limit)
        
        return jsonify({'logs': logs, 'total_entries': len(logs), 'success': True})
    except Exception as e:
        return jsonify({'error': 'Failed to retrieve logs', 'success': False}), 500


@app.route('/api/contact', methods=['POST'])
def contact_submit():
    try:
        data = request.get_json(force=True)
        name = (data.get('name') or '').strip()
        company = (data.get('company') or '').strip()
        email = (data.get('email') or '').strip()
        message = (data.get('message') or '').strip()
        
        if not name or not email or not message:
            return jsonify({'success': False, 'error': 'Required fields missing'}), 400
        
        if neon_db:
            neon_db.save_contact(name, email, message, company)
        
        return jsonify({'success': True, 'message': 'Contact received'})
    except Exception as e:
        return jsonify({'success': False, 'error': 'Failed to submit'}), 500


app_handler = app

if __name__ == '__main__':
    print("🚀 Starting LCB Fertilizers AI Assistant Backend...")
    print(f"📡 Groq API: {'✅' if api_key else '❌'}")
    print(f"🗄️  Neon DB: {'✅' if neon_db else '❌'}")
    print(f"🧠 RAG: {'✅' if rag_system else '❌'}")
    print(f"🌐 Languages: English, Hindi, Hinglish")
    print("🌐 Server: http://localhost:5001")
    app.run(debug=True, host='0.0.0.0', port=5001)