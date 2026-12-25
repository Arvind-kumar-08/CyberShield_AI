"""Generate a clearly labeled synthetic PDF for optional ingestion testing."""
from pathlib import Path
from uuid import uuid4
import fitz

def main():
    ident=uuid4().hex[:12]
    path=Path("data")/"evaluation"/"container_smoke"/f"smoke-{ident}.pdf"
    path.parent.mkdir(parents=True,exist_ok=True)
    with fitz.open() as doc:
        page=doc.new_page()
        page.insert_text((72,72), "Synthetic cybersecurity test handbook", fontsize=18)
        page.insert_textbox(fitz.Rect(72,105,520,600),
            "This is artificial test material for verifying the CyberShield document ingestion pipeline. "
            "It is not an official publication.\n\n"
            "Account safety: Use unique long passwords for each account and a password manager. "
            "Enable multi-factor authentication. Do not share passwords or one-time verification codes.\n\n"
            "Suspicious messages: Verify unexpected messages independently before opening links or attachments. "
            "Use known contact channels to confirm a request. Report suspected fraud to the appropriate organization.\n\n"
            "Shared computers: Never save account passwords on a public computer. Sign out after use.",
            fontsize=12)
        doc.save(path)
    print("Synthetic test PDF:",path.resolve())
    print("Document title: Container smoke test "+ident)

if __name__=="__main__":
    main()
