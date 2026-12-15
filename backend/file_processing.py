import io
import os
import uuid
import logging
from fastapi import UploadFile, HTTPException
import PyPDF2
import docx
from typing import Dict, Any
import json
import re

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Constants
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB
ALLOWED_EXTENSIONS = {'.pdf', '.docx', '.txt'}

def extract_upload_text(content: bytes, filename: str) -> str:
    """Plain text from a PDF, DOCX, or TXT upload. Raises HTTP 400 when it cannot be used."""
    extension = os.path.splitext(filename or "")[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Attach a PDF, DOCX, or TXT file.")
    if not content:
        raise HTTPException(status_code=400, detail="That file was empty.")
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=400, detail="That file is too large. Please keep it under 5 MB.")
    try:
        if extension == ".txt":
            text = content.decode("utf-8", errors="replace")
        elif extension == ".pdf":
            reader = PyPDF2.PdfReader(io.BytesIO(content))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        else:
            document = docx.Document(io.BytesIO(content))
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Could not read %s: %s", extension, exc.__class__.__name__)
        raise HTTPException(status_code=400, detail="That file could not be read. Attach a PDF, DOCX, or TXT file.")
    cleaned = " ".join(text.split())
    if not cleaned:
        raise HTTPException(status_code=400, detail="No text was found in that file.")
    return text.strip()


def extract_text_from_file(file_path: str) -> Dict[str, Any]:
    """
    Extract text and metadata from various file types
    """
    try:
        file_extension = os.path.splitext(file_path)[1].lower()
        
        if file_extension == '.pdf':
            return extract_text_from_pdf(file_path)
        elif file_extension in ['.docx', '.doc']:
            return extract_text_from_docx(file_path)
        elif file_extension == '.txt':
            return extract_text_from_txt(file_path)
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type: {file_extension}"
            )
            
    except Exception as e:
        logger.error(f"Error extracting text from file: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing file: {str(e)}"
        )

def save_uploaded_file(file: UploadFile, directory: str = "uploads") -> str:
    """
    Save an uploaded file and return its path
    """
    try:
        # Create directory if it doesn't exist
        os.makedirs(directory, exist_ok=True)
        
        # Generate unique filename
        file_extension = os.path.splitext(file.filename)[1]
        unique_filename = f"{uuid.uuid4()}{file_extension}"
        file_path = os.path.join(directory, unique_filename)
        
        # Save file
        file_content = file.file.read()
        with open(file_path, "wb") as buffer:
            buffer.write(file_content)
        
        # Reset file pointer
        file.file.seek(0)
        
        logger.info(f"File saved successfully: {file_path}")
        return file_path
        
    except Exception as e:
        logger.error(f"Error saving file: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error saving file: {str(e)}"
        )

async def process_jd_file(file: UploadFile) -> Dict[str, Any]:
    """
    Process job description file and extract structured information
    """
    try:
        # Check file extension
        file_extension = os.path.splitext(file.filename)[1].lower()
        if file_extension not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file type. Allowed types are: {', '.join(ALLOWED_EXTENSIONS)}"
            )

        # Save file temporarily
        file_path = save_uploaded_file(file, directory="jd_uploads")
        
        try:
            # Extract text and metadata
            content = extract_text_from_file(file_path)
            
            # Extract job details
            job_details = extract_job_details(content["content"])
            
            return {
                "content": content["content"],
                "title": job_details.get("title", "Untitled Position"),
                "company": job_details.get("company", "Unknown Company"),
                "metadata": content.get("metadata", {})
            }
            
        finally:
            # Clean up temporary file
            if os.path.exists(file_path):
                os.remove(file_path)
                logger.info(f"Temporary file removed: {file_path}")
                
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error processing JD file: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing job description: {str(e)}"
        )

async def process_resume_file(file: UploadFile) -> Dict[str, Any]:
    """
    Process resume file and extract structured information
    """
    try:
        # Check file extension
        file_extension = os.path.splitext(file.filename)[1].lower()
        if file_extension not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file type. Allowed types are: {', '.join(ALLOWED_EXTENSIONS)}"
            )

        # Save file temporarily
        file_path = save_uploaded_file(file, directory="resume_uploads")
        
        try:
            # Extract text and metadata
            content = extract_text_from_file(file_path)
            
            # Extract candidate information
            candidate_info = extract_candidate_info(content["content"])
            
            return {
                "content": content["content"],
                "candidate_name": candidate_info.get("name", "Unknown Candidate"),
                "email": candidate_info.get("email", ""),
                "metadata": content.get("metadata", {})
            }
            
        finally:
            # Clean up temporary file
            if os.path.exists(file_path):
                os.remove(file_path)
                logger.info(f"Temporary file removed: {file_path}")
                
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error processing resume file: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing resume: {str(e)}"
        )

def extract_text_from_pdf(file_path: str) -> Dict[str, Any]:
    """
    Extract text and metadata from PDF files
    """
    try:
        with open(file_path, 'rb') as file:
            reader = PyPDF2.PdfReader(file)
            text = ""
            metadata = {}
            
            # Extract text from each page
            for page in reader.pages:
                text += page.extract_text() + "\n"
            
            # Extract metadata if available
            if reader.metadata:
                metadata = {
                    "title": reader.metadata.get("/Title", ""),
                    "author": reader.metadata.get("/Author", ""),
                    "created": reader.metadata.get("/CreationDate", "")
                }
            
            return {
                "content": text.strip(),
                "metadata": metadata
            }
    except Exception as e:
        logger.error(f"Error extracting text from PDF: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing PDF file: {str(e)}"
        )

def extract_text_from_docx(file_path: str) -> Dict[str, Any]:
    """
    Extract text and metadata from DOCX files
    """
    try:
        doc = docx.Document(file_path)
        text = ""
        
        # Extract text from paragraphs
        for para in doc.paragraphs:
            text += para.text + "\n"
        
        # Extract text from tables
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    text += cell.text + " "
                text += "\n"
        
        # Extract metadata
        metadata = {
            "title": doc.core_properties.title or "",
            "author": doc.core_properties.author or "",
            "created": str(doc.core_properties.created) if doc.core_properties.created else ""
        }
        
        return {
            "content": text.strip(),
            "metadata": metadata
        }
    except Exception as e:
        logger.error(f"Error extracting text from DOCX: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing DOCX file: {str(e)}"
        )

def extract_text_from_txt(file_path: str) -> Dict[str, Any]:
    """
    Extract text from TXT files
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            text = file.read()
            return {
                "content": text.strip(),
                "metadata": {}
            }
    except Exception as e:
        logger.error(f"Error extracting text from TXT: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Error processing TXT file: {str(e)}"
        )

def extract_job_details(content: str) -> Dict[str, str]:
    """
    Extract job title and company from content
    """
    # Common patterns for job titles and company names
    title_patterns = [
        r"Job Title:\s*(.*?)(?:\n|$)",
        r"Position:\s*(.*?)(?:\n|$)",
        r"Role:\s*(.*?)(?:\n|$)",
        r"^([A-Z][A-Za-z\s]+(?:Developer|Engineer|Manager|Analyst|Designer))(?:\n|$)"
    ]
    
    company_patterns = [
        r"Company:\s*(.*?)(?:\n|$)",
        r"Organization:\s*(.*?)(?:\n|$)",
        r"Employer:\s*(.*?)(?:\n|$)",
        r"@\s*([A-Za-z0-9\s]+)(?:\n|$)"
    ]
    
    title = ""
    company = ""
    
    # Find job title
    for pattern in title_patterns:
        match = re.search(pattern, content, re.MULTILINE | re.IGNORECASE)
        if match:
            title = match.group(1).strip()
            break
    
    # Find company name
    for pattern in company_patterns:
        match = re.search(pattern, content, re.MULTILINE | re.IGNORECASE)
        if match:
            company = match.group(1).strip()
            break
    
    return {
        "title": title or "Untitled Position",
        "company": company or "Unknown Company",
    }


def short_role_title(content: str, fallback: str = "Role") -> str:
    """A role title short enough for a list row, never the whole job description."""
    text = (content or "").replace("\r", "\n").strip()
    if not text:
        return fallback
    extracted = (extract_job_details(text).get("title") or "").strip()
    if extracted and extracted.lower() not in {"untitled position", "practice role"} and len(extracted) <= 60:
        return _clip_title(extracted)
    first = ""
    for raw_line in text.split("\n"):
        line = raw_line.strip().lstrip("#").strip()
        line = re.sub(r"^(job title|position|role|title)\s*[:\-]\s*", "", line, flags=re.IGNORECASE).strip()
        if len(line) >= 2:
            first = line
            break
    if not first:
        first = text
    # A pasted JD is often one paragraph. The role is the first sentence, not the rest of the brief.
    sentence = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)[0].strip().strip(".")
    if len(sentence) >= 2:
        return _clip_title(sentence)
    return _clip_title(first) or fallback


def _clip_title(value: str, limit: int = 60) -> str:
    compact = " ".join((value or "").split())
    if len(compact) <= limit:
        return compact
    cut = compact[:limit].rsplit(" ", 1)[0].strip(" -–—,.;:")
    if len(cut) < 12:
        cut = compact[:limit].strip()
    return cut

def extract_candidate_info(content: str) -> Dict[str, str]:
    """
    Extract candidate name and email from resume content
    """
    # Patterns for name and email
    email_pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
    name_pattern = r'^([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)'
    
    email = ""
    name = ""
    
    # Find email
    email_match = re.search(email_pattern, content)
    if email_match:
        email = email_match.group(0)
    
    # Find name (usually at the start of resume)
    lines = content.split('\n')
    for line in lines[:3]:  # Check first 3 lines
        name_match = re.match(name_pattern, line.strip())
        if name_match:
            name = name_match.group(0)
            break
    
    return {
        "name": name or "Unknown Candidate",
        "email": email,
    }