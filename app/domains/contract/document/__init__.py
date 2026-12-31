"""등기부 문서: 업로드·추출·조회·확인·취소·분석 요청. (담당: 화영)

- router.py  : HTTP 처리 (/ai/v1/documents)
- service.py : 흐름 (업로드 → 추출 → 조회·확인·취소·분석)
- upload.py  : 파일 크기·형식 검사
- store.py   : 임시 저장소 (Valkey, 암호화, 1시간)
- crypto.py  : 저장값 암호화 (Fernet)
- extract.py : 추출 (지금은 mock, #60에서 OCR)
- fields.py  : 필수 항목·발급일 검사, 저장할 값 거르기, 고친 값 반영
"""
